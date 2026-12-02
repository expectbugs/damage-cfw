#!/usr/bin/env python3
"""The Damage settings extension (patches/damage_ext.c, damage_draw.c) against Damage FIRMWARE.md §0/§3/§4.

Context: host/README.md. Every expected byte below is written by hand from the
contract text, not from the C. Runs the x86 host harness; no device involved.

    python3 host/test_damage_ext.py

What the harness models that matters here: only the RIGHT lens sends (the stock
senders refuse on the left lens — FUN_00475b14 -> FUN_0046f258; h_send does the same),
so a left-lens check reads the context through `dmg` instead; the display task's
refresh call advances the cycle counter by 1,234 µs, so the F1.3 stamp is 1,234 here;
the worker's own stamp brackets the whole dispatch, which on the host includes the
synchronous refresh, so a presented frame's worker figure reads 1,234 too (on the
glasses the display task runs on its own; the figure there is the real worker time);
`panel 0|1` is the display task's panel-on word (a type-3 refresh skips the refresh
call while it is 0) and `refresh` one stock type-3 refresh with no Damage job pending.
"""
import json, pathlib, struct, subprocess, sys, zlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_vectors                                      # the harness build

def varint(v):
    out = bytearray()
    while True:
        b = v & 0x7F; v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v: return bytes(out)

def field(num, value): return varint(num << 3) + varint(value)
def ldelim(num, body): return varint((num << 3) | 2) + varint(len(body)) + body
def control(op, arg): return bytes([0x08, 1, 0x10, 0]) + ldelim(112, b"DM" + bytes([1, op, arg & 0xFF, arg >> 8]))
FC_ACQUIRE = bytes([0x08, 1, 0x10, 0]) + ldelim(101, b"FC" + bytes([1, 5, 1, 0]))
FC_RELEASE = bytes([0x08, 1, 0x10, 0]) + ldelim(101, b"FC" + bytes([1, 6, 1, 0]))
OP_TELEMETRY, OP_FLAGS_SET, OP_FLAGS_CLEAR, OP_CACHE_INFO, OP_CACHE_SIZE = 1, 2, 3, 4, 5
FLAG_PRESENTED, FLAG_CACHE_KEEP, FLAG_DRAW2, FLAG_PROBE = 0x0001, 0x0002, 0x0004, 0x8000
FLAG_ENGINE, FLAG_ZWRITE = 0x0008, 0x0020               # C1 (FIRMWARE.md §5.8)
FEATURES = 0x11FDFF                                     # telemetry, flags, presented, cache-keep, self-test, v2 drawing, the link,
                                                        # C1's engine (bit 7) and riders (bit 8), C2's local input (bit 10),
                                                        # C3's effects (bit 11), C4's ROWS (bit 12) and Pulse (bit 13), AF1's
                                                        # FLOW (bit 14) and squeeze (bit 15), AF2's BURN (bit 16), AF2b's decay
                                                        # backdrop (bit 20); bit 9 (the
                                                        # link item) is not in C1 to C4
FLAG_BIND = 0x0010                                      # C2 (FIRMWARE.md §6.8)
FLAG_EFFECTS = 0x0040                                   # C3 (FIRMWARE.md §7.9)
CONTRACT = 2
CACHE_SIZE = 65536

def telemetry(req, tick, flags, status, lease_left, lens, worker=0, transfer=0, presents=0, gen=0,
              cache=False, crc=None, st=None, size=CACHE_SIZE, ref=None, path=0, panel=0x70b024,
              free=None, big=None, diag=0, eng=(0, 0, 0, 0), step_us=None, local=(0, 0, 0, 0), fire_us=None, effects=0,
              pulse=(0, 0)):
    # §3: 1 id · 2 uptime · 3 flags · 4 the status register · 5 worker µs · 6 copy µs · 10 the panel
    # record (the host's modeled JBD4010 one) · 11 diagnostics ·
    # 12 lease ms left · (13 boot count: not sent by this build) · 14 lens · 15 last transfer µs ·
    # 16 direct presents · 17 cache generation · 18 cache size when allocated · 19 cache CRC-32
    # (CACHE_INFO only, when allocated) · 20 self-test steps · 21/22 the last step's refusal and
    # scratch CRC-32 (after a step) · 23/24/25 the last image-lane refusal's mode byte, reason and copy
    # sequence (once one was recorded) · 26 the last Damage transfer's path (0 full, 1 the partial rows)
    # (7-9 are not known on the host unless a test plants arenas (`arena`): the heap arenas are unmapped
    # there; 10 is the modeled JBD4010 record) · C1: 27/28/29 the largest free block of arenas 13/20/27
    # in KiB, from the same walk as 7-9 and omitted with them; 11 bit 5 a package that did not fit.
    # `free` and `big` map an arena (13, 20, 27) to its KiB. C1 F2b (§5.8, A.11): 30 the open slots (bits
    # 0-3), the drawing ones (4-7), the thread made (8) · 31 the last notify-114 sequence · 32 the thread's
    # successful puts · 33 the steps folded — always sent; 34 the last drawing present's step µs, once a
    # step was drawn this boot. `eng` = (30, 31, 32, 33). C2 (§6.8): 35 matched events since boot · 36 the lens's S ·
    # 38 reports whose send returned non-zero · 39 the event ids with a live entry — always sent; 37 the last fire that
    # drew (µs), once one did this boot. `local` = (35, 36, 38, 39), `fire_us` = 37. C3 (§7.9): 40, always — bits 0-3 the
    # slots that own, bits 4-7 the slots a PLAY-AFTER opened that have drawn nothing; `effects` = 40. C4 F3 (§8.7): 42 the
    # last level this lens posted (0: none this boot), 43 its posts since boot — always; `pulse` = (42, 43). (41, the display
    # task's stack margin, is sent once read and is not modeled here.)
    free, big = free or {}, big or {}
    body = (field(1, req) + field(2, tick) + field(3, flags) + field(4, status) + field(5, worker) + field(6, 0)
            + b"".join(field(7 + i, free[a]) for i, a in enumerate((13, 20, 27)) if a in free)
            + (field(10, panel) if panel else b"")
            + field(11, diag) + field(12, lease_left) + field(14, lens) + field(15, transfer) + field(16, presents)
            + field(17, gen))
    if cache: body += field(18, size)
    if cache and crc is not None: body += field(19, crc)
    body += field(20, st[0] if st else 0)
    if st: body += field(21, st[1]) + field(22, st[2])
    if ref: body += field(23, ref[0]) + field(24, ref[1]) + field(25, ref[2])
    body += field(26, path)
    body += b"".join(field(27 + i, big[a]) for i, a in enumerate((13, 20, 27)) if a in big)
    body += b"".join(field(30 + i, v) for i, v in enumerate(eng))
    if step_us is not None: body += field(34, step_us)
    body += field(35, local[0]) + field(36, local[1])
    if fire_us is not None: body += field(37, fire_us)
    body += field(38, local[2]) + field(39, local[3])
    body += field(40, effects)
    body += field(42, pulse[0]) + field(43, pulse[1])
    return bytes([0x08, 3, 0x10, 0]) + ldelim(111, body)

def presented(seq, worker, transfer, lens=1, path=0):
    # field 113 DamagePresented { 1 sequence, 2 worker µs, 3 copy µs, 4 transfer µs, 5 lens, 6 path }
    return bytes([0x08, 3, 0x10, 0]) + ldelim(113, field(1, seq) + field(2, worker) + field(3, 0) + field(4, transfer) + field(5, lens) + field(6, path))

def keyframe_hex():
    """A real mode-6 keyframe: the first message of the v1-keyframe vector (Damage's inputs)."""
    vec = json.loads((run_vectors.DEFAULT_DIR / "v1-keyframe.json").read_text())
    return next(op["msg"] for st in vec["steps"] for op in st["ops"] if "msg" in op)

def run(commands):
    r = subprocess.run([str(run_vectors.BIN)], input="\n".join(commands) + "\n", capture_output=True, text=True)
    if r.returncode != 0: sys.exit(f"harness exited {r.returncode}: {r.stderr}")
    return [l for l in r.stdout.splitlines() if l.strip()]

def sends(lines): return [l for l in lines if l.startswith("send ")]
def dmg(lines):
    """The last `dmg` line as a dict (host_damage_state's order)."""
    l = [x for x in lines if x.startswith("dmg ")][-1].split()
    keys = ["flags", "status", "gen", "latched", "presents", "transferUs", "stSeq", "stRefused", "stCrc", "cache", "directActive",
            "refSeen", "refMode", "refReason", "refSeq", "cacheBytes", "lastPath", "partials", "slotBytes",
            "directPresented"]
    return {k: (int(v, 16) if k == "stCrc" else int(v)) for k, v in zip(keys, l[1:])}
def rcs(lines): return [int(l.split()[1]) for l in lines if l.startswith("rc ")]

# ---- C1 F2a: mode 26 (Damage FIRMWARE.md §5.4-§5.6, §5.8; C1-decisions A) — written from the contract text ----
WAIT, FILL, DRAW, REVEAL = 0, 1, 2, 3
SELF, NONE = 0x20, 0xFF
def seg(verb, steps, ease=0, kind=0, src=0, xL=0, xR=0, y=0, dxL=0, dxR=0, dy=0, lvl0=0, lvl1=0, opt=0, table=0,
        h0=0, h1=0, anchor=0, pref0=0, pref1=0, z0=0, z1=0):
    # verb · steps · ease · kind · src u16 · xL · xR · y · dxL · dxR · dy s16 · lvl0 · lvl1 · opt · 0 · table u16 · h0 · h1 ·
    # anchor · 0 · pref0 · pref1 (32 B, §5.4)
    return struct.pack("<BBBBHhhhhhhBBBBHHHBBBB", verb, steps, ease, kind, src, xL, xR, y, dxL, dxR, dy, lvl0, lvl1, opt,
                       z0, table, h0, h1, anchor, z1, pref0, pref1)
def rect(l, t, w, h): return struct.pack("<HHHH", l, t, w, h)
def track(segs, back, area, areaR=None, perlens=None, z=0):
    pl = (1 if areaR else 0) if perlens is None else perlens
    return bytes([len(segs), back, pl, z]) + rect(*area) + (rect(*areaR) if areaR else b"") + b"".join(segs)
def prog(*tracks, version=1, extra=b"", ntracks=None):
    body = b"".join(tracks) + extra
    return bytes([version, len(tracks) if ntracks is None else ntracks]) + (4 + len(body)).to_bytes(2, "little") + body
def table(*E): return bytes([len(E), 0]) + struct.pack(f"<{len(E)}h", *E)
def pref(field, param=0): return 0x80 | (field << 2) | param
def m19(off4, data): return "msg " + (bytes([19]) + off4.to_bytes(2, "little") + len(data).to_bytes(2, "little") + data).hex()
def play(slot, period=34, prog4=16, tag=0x1234, cap4=0, P=(0, 0, 0, 0)):
    return "msg " + (bytes([26, 0, slot, period]) + struct.pack("<HHH4h", prog4, tag, cap4, *P)).hex()
def retarget(slot, P=(0, 0, 0, 0)): return "msg " + (bytes([26, 1, slot]) + struct.pack("<4h", *P)).hex()
def close(slot): return "msg " + bytes([26, 2, slot]).hex()
def motion(seq, outcome, uptime, slot=None, tag=None, ordinal=0, drawn=0, folded=0, crc=0, us=0, reason=0):
    # field 114 DamageMotion (§5.8, A.2): outcomes 0/1 carry 1-11; outcome 2 carries 1, 2/3 when held, 4, 10, 11
    b = field(1, seq) + (field(2, slot) if slot is not None else b"") + (field(3, tag) if tag is not None else b"") + field(4, outcome)
    if outcome != 2: b += field(5, ordinal) + field(6, drawn) + field(7, folded) + field(8, crc) + field(9, us)
    return f"send 1 9 {(bytes([0x08, 3, 0x10, 0]) + ldelim(114, b + field(10, reason) + field(11, uptime))).hex()}"
def batch_hex(*subs): return (bytes([8, len(subs)]) + b"".join(len(x).to_bytes(2, "little") + x for x in subs)).hex()
def packed(px, w, h):
    """tight packed rows, (w+1)/2 bytes, high nibble first, from `px`'s one digit per pixel"""
    return b"".join(bytes.fromhex(px[r * w:(r + 1) * w] + ("0" if w % 2 else "")) for r in range(h))

def motion_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 v2 record of level 15, at off4 4 (bytes 16..22)
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
           "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, REC), m19(16, P1)]
    def msends(lines): return [l for l in sends(lines) if l.split()[3][8:12] == "9207"]   # field 114's tag
    def pxs(lines): return [l.split()[1] for l in lines if l.startswith("px ")]
    def insts(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("inst ")]
    def engw(lines): return [int(l.split()[1]) for l in lines if l.startswith("eng ") and not l.startswith("eng claim")]
    def engos(lines): return [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("engos ")][-1]
    def presents(lines): return [int(l.split()[4]) for l in lines if l.startswith("crc ")]
    def refusals(setup, msgs, lens="R"):
        cmds = [("lens " + lens) if c == "lens R" else c for c in setup]
        for m in msgs: cmds += [m, "dmg", "eng"]
        lines = run(cmds)
        d = [l for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-len(msgs):]
        return [(r[i], dmg([d[i]])["refMode"], dmg([d[i]])["refReason"], engw(lines)[i]) for i in range(len(msgs))]
    def refused(reason, n=1): return [(-1, 26, reason, 0)] * n

    print("-- C1 F2a: mode 26's check order (§5.5, A.6, A.9, A.10): each message fails the named check and a later one")
    bad_area = (630, 10, 20, 8)
    def P(*tracks, **kw): return m19(16, prog(*tracks, **kw))
    T0 = track([seg(FILL, 4, kind=5)], 2, bad_area)                   # its area is off the panel (a later check: 2)
    check("no shadow (4) first, before the length", refusals(["lens R", "tick 1000", "shadow 0"], ["msg 1a00" + "00" * 15]), refused(4))
    check("length (1): a PLAY a byte short, a RETARGET a byte short, a CLOSE a byte long, the mode byte alone (no lease either)",
          refusals(["lens R", "tick 1000"], ["msg 1a00" + "00" * 15, "msg 1a01" + "00" * 8, "msg 1a020000", "msg 1a"]), refused(1, 4))
    check("the lease (3), with DRAW2 off too", refusals(["lens R", "tick 1000"], [play(0)]), refused(3))
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    check("DRAW2 (9) with ENGINE armed alone and a slot past 3", refusals(lease + ["settings " + control(OP_FLAGS_SET, FLAG_ENGINE).hex()],
          [play(4)]), refused(9))
    check("ENGINE (15) with DRAW2 armed alone and a slot past 3", refusals(lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex()],
          [play(4)]), refused(15))
    # C2: subs 3-5 are COMMIT, DISCARD and SETTLE on a bit-10 build, so the unknown sub here is 0x40 (the build spec's 9.2
    # class: an input made build-neutral, its expectation unchanged)
    check("slot, period and sub (12): a PLAY slot 4 naming no program, periods 15 and 129, sub 0x40, CLOSE slot 4, RETARGET"
          " slot 4 (12 before 16)", refusals(arm, [play(4, prog4=0x3000), play(0, period=15, prog4=0x3000), play(0, period=129),
                                            "msg 1a4000", close(4), retarget(4)]), refused(12, 6))
    check("RETARGET of an empty slot (16) whose program would not walk either", refusals(arm, [retarget(1, (999, 0, 0, 0))]), refused(16))
    sd = dict(steps=4, kind=0, src=4, xL=12, y=11, lvl0=15, lvl1=15)
    fives = [P(T0, version=2), P(T0, ntracks=0), P(T0, ntracks=9), P(T0, extra=b"\x00"),
             P(bytes([0, 2, 0, 0]) + rect(*bad_area)), P(track([seg(FILL, 4, kind=5)], 16, bad_area)),
             P(track([seg(FILL, 4, kind=5)], 2, bad_area, perlens=2)), P(track([seg(FILL, 4, kind=5)], 2, bad_area, z=1)),
             P(track([seg(4, 4)], 2, bad_area)), P(track([seg(FILL, 4, ease=3, kind=5)], 2, bad_area)),
             P(track([seg(DRAW, **dict(sd, kind=1))], 2, bad_area)), P(track([seg(REVEAL, 4, kind=1, src=4)], 2, bad_area)),
             P(track([seg(DRAW, **sd, opt=0x01)], 2, bad_area)), P(track([seg(FILL, 4, kind=5, opt=0x10)], 2, bad_area)),
             P(track([seg(REVEAL, 4, kind=0, src=4, opt=0x10)], 2, bad_area)),
             P(track([seg(DRAW, **sd, anchor=3)], 2, bad_area)), P(track([seg(DRAW, **sd, z0=1)], 2, bad_area)),
             P(track([seg(DRAW, **sd, z1=1)], 2, bad_area)), P(track([seg(DRAW, **sd, pref0=pref(14))], 2, bad_area)),
             P(track([seg(DRAW, **dict(sd, src=0x3F00))], 2, bad_area)), P(track([seg(DRAW, **dict(sd, src=0x200))], 2, bad_area)),
             P(track([seg(DRAW, **sd, ease=2, table=0x100)], 2, bad_area)) + "\n" + m19(0x100, table(1024, 2048, 4096)),
             P(track([seg(DRAW, **sd, ease=2, table=0x100)], 2, bad_area)) + "\n" + m19(0x100, table(1, 2, 3, 4095)),
             P(track([seg(DRAW, **sd, ease=2, table=0x100)], 2, bad_area)) + "\n" + m19(0x100, bytes([4, 1]) + table(1, 2, 3, 4096)[2:]),
             P(track([seg(DRAW, **sd, ease=2, table=0x3FFF)], 2, bad_area))]
    got = []
    for f in fives:
        got += refusals(arm + f.split("\n"), [play(0)])
    check(f"the record walk (5) before the areas (2): {len(fives)} malformed programs — version, track count 0 and 9, a"
          " trailing byte, 0 segments, backdrop 16, perLens 2, a track's reserved byte, verb 4, ease 3, DRAW kind 1, REVEAL"
          " kind 1, an opt bit DRAW, FILL or REVEAL does not use, anchor 3 (outside a bit-10 build's 0..2, C2 §6.6), both reserved bytes, a pref field 14, a record past"
          " the cache, a record that is not one, a table whose n is not the steps, whose E[n] is not 4096, whose reserved byte"
          " is set, past the cache", got, refused(5, len(fives)))
    check("a program past the cache, and a PLAY with no cache at all (5)",
          refusals(arm, [play(0, prog4=0x4000)]) + refusals(arm[:5], [play(0)]), refused(5, 2))
    lvl16 = track([seg(FILL, 4, kind=16)], 2, (10, 10, 20, 8))
    check("areas (2) before the values (12): off the panel, empty, a pair of two sizes, a pair of two row ranges",
          refusals(arm, [P(track([seg(FILL, 4, kind=16)], 2, bad_area)), play(0), P(track([seg(FILL, 4, kind=16)], 2, (10, 10, 0, 8))),
                         play(0), P(track([seg(FILL, 4, kind=16)], 2, (10, 10, 20, 8), (12, 10, 21, 8))), play(0),
                         P(track([seg(FILL, 4, kind=16)], 2, (10, 10, 20, 8), (12, 11, 20, 8))), play(0)])[1::2], refused(2, 4))
    check("a pair whose RIGHT rect is off the panel is refused (2) on the LEFT lens too: every pair whole, both lenses",
          refusals(arm, [P(track([seg(FILL, 4, kind=16)], 2, (10, 10, 20, 8), (630, 10, 20, 8))), play(0)], lens="L")[1:], refused(2))
    check("a `none` backdrop (2) before the values: on the first track, and outside the one earlier track",
          refusals(arm, [P(track([seg(FILL, 4, kind=16)], NONE, (10, 10, 20, 8))), play(0),
                         P(lvl16, track([seg(FILL, 4, kind=5)], NONE, (25, 10, 20, 8))), play(0)])[1::2], refused(2, 2))
    capbad = track([seg(WAIT, 4)], SELF, (40, 40, 8, 8))                # with cap 0x3FFF its capture leaves the cache (a later 5)
    vals = [track([seg(DRAW, **sd, pref0=pref(10))], 2, (10, 10, 20, 8)),                 # lvl1 = P0 = 16
            track([seg(DRAW, **sd, pref0=pref(10, 1))], 2, (10, 10, 20, 8)),              # lvl1 = the low byte of P1 = 0x0110
            lvl16, track([seg(FILL, 4, kind=5, h0=1)], 2, (10, 10, 20, 8)),
            track([seg(FILL, 4, kind=5, pref0=pref(13, 2))], 2, (10, 10, 20, 8)),         # steps = P2 = 0
            track([seg(FILL, 200, kind=5), seg(WAIT, 4, pref0=pref(13, 3))], 2, (10, 10, 20, 8)),   # T = 200 + P3 = 256
            track([seg(REVEAL, 4, kind=3, src=16, dxL=4, dy=4)], 2, (10, 10, 20, 8)),
            track([seg(REVEAL, 4, kind=3, src=5, dxL=4, dy=0)], 2, (10, 10, 20, 8)),
            track([seg(DRAW, **dict(sd, steps=2, lvl0=0), ease=2, table=0x100)], 2, (10, 10, 20, 8)),
            track([seg(REVEAL, 2, kind=3, src=5, dxL=4, dy=4, ease=2, table=0x100)], 2, (10, 10, 20, 8))]
    got = []
    for v in vals:
        got += refusals(arm + [m19(0x100, table(5000, 4096)), P(v, capbad)], [play(0, cap4=0x3FFF, P=(16, 0x0110, 0, 56))])
    check("the values after substitution (12) before the capture range (5): a level 16 through P0, through the low byte of"
          " P1 = 0x0110, a FILL level 16, h0 = 1, steps 0 through P2, T = 256 through P3, a level source of level 16 and of"
          " height 0, an overshoot table taking a DRAW's level to 18 and a REVEAL's extent past F", got, refused(12, len(vals)))
    check("the capture range (5): past the cache (with the thread's flags failing too), meeting the PLAY's own first range",
          refusals(arm + [P(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)), capbad), "engnull 1"],
                   [play(0, cap4=0x3FFF), play(0, cap4=17)]), refused(5, 2))
    two = prog(track([seg(DRAW, **dict(sd, pref0=pref(0)))], 2, (10, 10, 20, 8)), track([seg(WAIT, 4)], SELF, (40, 40, 4, 4)))
    lines = run(arm + [m19(16, two), m19(500, REC), play(0, cap4=250, P=(4, 0, 0, 0)), "dmg", "eng",
                       retarget(0, (500, 0, 0, 0)), "dmg", "eng", "inst 0"])
    check("a RETARGET whose new first range (its P substitutes src past the capture) meets the capture range (5)",
          (rcs(lines)[-2:], [(x["refMode"], x["refReason"]) for x in (dmg([l]) for l in lines if l.startswith("dmg "))][-1], engw(lines)),
          ([0, -1], (26, 5), [0, 0]))
    lines = run(arm + ["engnull 1", play(0), "dmg", "eng", "engos", "engnull 0", play(0), "engos", "eng",
                       "engnull 2", play(1, prog4=16), "engos"])
    check("the thread and flags at first use (11): a null flags handle refuses the PLAY and the next one makes both, flags"
          " first, once", (rcs(lines)[-3:], dmg(lines)["refReason"], engos(lines)[:3]), ([-1, 0, 0], 11, [2, 1, 2]))
    lines = run(arm + ["engnull 2", play(0), "dmg", "engos", "engnull 0", play(0), "engos"])
    check("a null thread handle refuses the PLAY (11) and the next one tries again, the flags kept",
          (rcs(lines)[-2:], dmg(lines)["refReason"], [l for l in lines if l.startswith("engos")][0].split()[1:4], engos(lines)[:3]),
          ([-1, 0], 11, ["1", "1", "0"], [1, 2, 1]))
    lines = run(arm + ["eng claim", play(0), "dmg", "eng", "eng letdown", play(0), "eng"])
    check("a PLAY that cannot claim the word (14) leaves the holder's word as it was; after the let-down it opens",
          (rcs(lines)[-2:], dmg(lines)["refReason"], engw(lines)), ([-1, 0], 14, [1, 0]))

    print("-- C1 F2a: notify 114 (§5.8, A.2)")
    lines = run(["lens R", "tick 1000", play(2, tag=0xBEEF), "tick 1001", close(3), "tick 1002", "msg 1a", "tick 1003",
                 "msg 1a41ff", "tick 1004", retarget(1)])   # C2: an unknown sub is 6..255 (0x41; it was 5)
    check("a refusal's body: outcome 2 with the reason; the slot when the message held one, the tag when a PLAY held it; the"
          " sequence counts every body; uptime the OS tick", msends(lines),
          [motion(1, 2, 1000, slot=2, tag=0xBEEF, reason=3), motion(2, 2, 1001, slot=3, reason=3), motion(3, 2, 1002, reason=1),
           motion(4, 2, 1003, reason=3), motion(5, 2, 1004, slot=1, reason=3)])
    check("the left lens captures the same and sends nothing", msends(run(["lens L", "tick 1000", play(2)])), [])

    print("-- C1 F2a: PLAY — END in the shadow, the instance, the thread (§5.4-§5.6)")
    want_end = "5" * 20 + ("5" * 6 + "f" * 8 + "5" * 6) * 4 + "5" * 60
    lines = run(arm + ["dmg", "crc", "tick 1500", play(0, P=(1, 2, 3, 4)), "px 10 10 20 8", "px 12 11 16 6", "inst 0", "eng",
                       "engos", "crc", "dmg"])
    px, ins = pxs(lines), insts(lines)[0]
    crc = zlib.crc32(packed(px[0], 20, 8) + packed(px[1], 16, 6))
    check("END is in the shadow at the PLAY: the FILL track's level, the DRAW track's record at its final x (12 + 4), clipped"
          " to its area", px[0], want_end)
    check("the instance: drawing, T 8, d 1 (step 1 drawn by the PLAY's own present, §5.3; F2b), ordinal 0, t0 this tick, the"
          " first range [16, 156) over its record and program, no capture, the END CRC over its areas' packed rows in track order",
          ins[:13], [1, 8, 1, 0, 1500, 16, 156, 0, 0, crc, 0x1234, 34, 16])
    check("the word is down, the PLAY presented, field 17 is unchanged, the flag set once, the thread and flags made once:"
          " the stack 8-byte aligned, 2,048 B, priority 44, a 0x80-byte control block, attr_bits 0",
          (engw(lines), presents(lines)[1] - presents(lines)[0], dmg(lines)["gen"], engos(lines)),
          ([0], 1, 2, [1, 1, 1, 1, 2048, 44, 0x80, 0]))
    PL = prog(track([seg(DRAW, 4, src=4, xL=100, xR=104, y=100, lvl0=15, lvl1=15)], 0, (96, 96, 24, 12), (100, 96, 24, 12)))
    pl = [pxs(run([c.replace("lens R", "lens " + s) for c in arm] + [m19(16, PL), play(0), "px 96 100 32 1"]))[0] for s in "LR"]
    check("a per-lens track: each lens its own area and x (LEFT 100 in [96, 120), RIGHT 104 in [100, 124))",
          [pl[0][:24], pl[1][4:28]], ["0000" + "f" * 8 + "0" * 12] * 2)

    print("-- C1 F2a: the `self` captures (§5.4, A.5)")
    PC = prog(track([seg(WAIT, 2)], SELF, (40, 40, 5, 3)), track([seg(FILL, 2, kind=3)], 0, (60, 60, 4, 2)),
              track([seg(DRAW, 2, kind=2, xL=81, y=80, lvl0=15, lvl1=15)], 7, (80, 80, 6, 2)))
    def varints(b, i):
        v = sh = 0
        while True:
            x, i = b[i], i + 1
            v |= (x & 0x7F) << sh; sh += 7
            if not x & 0x80: return v, i
    def cachecrc(lines):
        pkg = bytes.fromhex([l for l in sends(lines) if "fa06" in l][-1].split()[3])   # 08 03 10 00, then field 111
        n, i = varints(pkg, 6)
        body, i = pkg[i:i + n], 0
        while i < len(body):
            tag, i = varints(body, i)
            v, i = varints(body, i)
            if tag >> 3 == 19: return v
    lines = run(arm + [m19(16, PC), "px 40 40 5 3", "px 80 80 6 2", "dmg", play(0, cap4=0x100), "inst 0", "cachehex 1024 18",
                       "px 80 80 6 2", "dmg", "settings " + control(OP_CACHE_INFO, 5).hex(), "cachehex 0 65536"])
    px, ins, ch = pxs(lines), insts(lines)[0], [l.split()[1] if len(l.split()) > 1 else "" for l in lines if l.startswith("cachehex")]
    cap0, cap2 = packed(px[0], 5, 3), packed(px[1], 6, 2)
    check("only the tracks that use `self` capture (its backdrop, or a DRAW of it), in track order, each 4-byte aligned:"
          " cap4 256, none, 259; the capture range [1024, 1042)", (ins[7:9], ins[16:]), ([1024, 1042], [256, 0xFFFF, 259]))
    check("each capture is the shadow's area as it was before the PLAY, tight packed rows", ch[0], (cap0 + bytes(3) + cap2).hex())
    check("END draws the capture moved by one (x 81) over the level-7 backdrop, clipped to its area",
          px[2], "7" + px[1][0:5] + "7" + px[1][6:11])
    check("a capture is not a cache write: field 17 unchanged; RIGHT's field 19 covers it",
          (dmg(lines)["gen"], cachecrc(lines)), (3, zlib.crc32(bytes.fromhex(ch[1]))))
    PLc = prog(track([seg(WAIT, 2)], SELF, (40, 40, 4, 2), (300, 40, 4, 2)))
    caps = [[l.split()[1] for l in run([c.replace("lens R", "lens " + s) for c in arm] + [m19(16, PLc), "px 40 40 4 2", "px 300 40 4 2",
             play(0, cap4=0x100), "cachehex 1024 4"]) if l.startswith(("px", "cachehex"))] for s in "LR"]
    check("per lens: each lens captures its own area (LEFT's at (40, 40), RIGHT's at (300, 40))",
          [caps[0][2], caps[1][2]], [packed(caps[0][0], 4, 2).hex(), packed(caps[1][1], 4, 2).hex()])

    PV = prog(track([seg(REVEAL, 3, kind=3, src=9, xL=50, y=50, dxL=6, dy=3, opt=0x05)], 2, (48, 48, 12, 8)),
              track([seg(REVEAL, 2, kind=0, src=4, xL=70, y=50, opt=0x02)], 0, (68, 48, 12, 8)),
              track([seg(DRAW, 2, kind=2, xL=90, y=48, lvl0=15, lvl1=15, opt=0x20)], 1, (90, 48, 4, 2)))
    lines = run(arm + [m19(16, PV), "px 90 48 4 2", play(0, cap4=0x100), "px 48 48 12 8", "px 68 48 12 8", "px 90 48 4 2"])
    px = pxs(lines)
    check("END of a REVEAL is its whole source at rest (a level-9 6x3 source slid from the bottom, a record wiped from the"
          " left); a DRAW of `self` goes through the LUT (inverse) like a record",
          px[1:], ["2" * 24 + ("22" + "9" * 6 + "2222") * 3 + "2" * 36, "0" * 24 + ("00" + "f" * 8 + "00") * 4 + "0" * 24,
                   "".join("%x" % (15 - int(c, 16)) for c in px[0])])

    print("-- C1 F2a: CLOSE, and the closes a PLAY makes (§5.5, §5.6)")
    lines = run(arm + ["tick 1500", play(0), "inst 0", "crc", "tick 1600", close(0), "inst 0", "crc", close(0), close(3), "crc"])
    end_crc = insts(lines)[0][9]
    p0 = presents(lines)[0]
    # C1-R1 item 1 (the lead's ruling, 2026-11-15): an accepted CLOSE presents like every gated message; F2a's
    # expectation here was "it does not present" ([p0, p0])
    check("CLOSE of a drawing instance empties the slot and sends outcome 1 with fields 1-11 (its END CRC, ordinal 0); an"
          " accepted CLOSE presents, alone its own present (C1-R1 item 1), a CLOSE of an empty slot too, and sends nothing",
          (msends(lines), insts(lines)[1][0], presents(lines), rcs(lines)[-2:]),
          ([motion(1, 1, 1600, slot=0, tag=0x1234, crc=end_crc, drawn=1)], 0, [p0, p0 + 1, p0 + 3], [0, 0]))
    P2 = prog(track([seg(FILL, 2, kind=9)], 2, (25, 12, 10, 4)))
    P3 = prog(track([seg(FILL, 2, kind=9)], 2, (200, 200, 10, 10)))
    lines = run(arm + [m19(64, P2), m19(96, P3), "tick 2000", play(0, tag=1), play(1, prog4=96, tag=2), "tick 2001",
                       play(2, prog4=64, tag=3), "inst 0", "inst 1", "inst 2", "tick 2002", play(1, prog4=96, tag=4),
                       "tick 2003", close(0xFF), "inst 1", "inst 2"])
    st = [i[0] for i in insts(lines)]
    check("a PLAY closes every open instance whose areas meet its own (slot 0 under slot 2's) and leaves the rest (slot 1);"
          " a PLAY into a slot closes the one there; CLOSE 0xFF closes all, one body each in slot order",
          (st, msends(lines)), ([0, 1, 1, 0, 0], [motion(1, 1, 2001, slot=0, tag=1, drawn=1, crc=None or insts(run(arm + [m19(64, P2),
              m19(96, P3), "tick 2000", play(0, tag=1), "inst 0"]))[0][9]),
              motion(2, 1, 2002, slot=1, tag=2, drawn=1, crc=insts(lines)[1][9]),
              motion(3, 1, 2003, slot=1, tag=4, drawn=1, crc=insts(lines)[1][9]), motion(4, 1, 2003, slot=2, tag=3, drawn=1, crc=insts(lines)[2][9])]))
    lines = run(arm + [m19(96, P3), "tick 2400", play(0, prog4=96, tag=6), "inst 0", play(0), "inst 0"])
    check("a PLAY into a slot closes the instance there though nothing else of it meets (P3 at (200, 200), then P1)",
          ([i[0] for i in insts(lines)], msends(lines)), ([1, 1], [motion(1, 1, 2400, slot=0, tag=6, drawn=1, crc=insts(lines)[0][9])]))
    PK = prog(track([seg(WAIT, 2)], SELF, (300, 300, 4, 4)))
    lines = run(arm + [m19(64, P3), m19(200, PK), "tick 2500", play(1, prog4=64, tag=5), "inst 1", play(0, prog4=200, cap4=64),
                       "inst 1", "inst 0"])
    check("a PLAY closes every open instance whose read ranges its capture range meets (slot 1's program at 256, under"
          " a capture at [256, 264))", ([i[0] for i in insts(lines)], msends(lines)),
          ([1, 0, 1], [motion(1, 1, 2500, slot=1, tag=5, drawn=1, crc=insts(lines)[0][9])]))
    hinted = "msg " + batch_hex(bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0]))
    lines = run(arm + ["msg 0701", "msg " + kf, "tick 1000", play(0), "tick 2000", "wake", hinted, "dmg", hinted, "dmg",
                       "msg " + batch_hex(bytes([26, 2, 0]), bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0])), "dmg"])
    check("a CLOSE marks the panel stale, so the batch it rides in presents whole although it carries a hint (§5.5:"
          " \"the next present shows the shadow ... whole\"), here of an instance that is open and done (F2b: a present while"
          " one draws goes whole anyway); without it the hint stands; the first hinted batch after the last step goes whole (A.12)",
          [x["lastPath"] for x in (dmg([l]) for l in lines if l.startswith("dmg "))], [0, 1, 0])
    lines = run(arm + ["tick 3000", play(0), "msg " + batch_hex(bytes([26, 2, 0]), bytes([26, 0, 9]) + bytes(15)), "dmg"])
    check("in a batch: a CLOSE's body, then the refusal that ends the batch (12), in that order", msends(lines),
          [motion(1, 1, 3000, slot=0, tag=0x1234, drawn=1, crc=insts(run(arm + ["tick 3000", play(0), "inst 0"]))[0][9]),
           motion(2, 2, 3000, slot=9, tag=0, reason=12)])

    print("-- C1 F2a: a cache write closes what it meets (§5.6), a live keyframe and mode 11 (A.7, A.8)")
    PB = prog(track([seg(DRAW, 2, src=4, xL=12, y=11, lvl0=15, lvl1=15)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 2, src=100, xL=12, y=11, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    pb = arm + [m19(100, REC), m19(16, PB), "tick 4000"]
    def entries2(*es): return b"".join(o.to_bytes(2, "little") + len(d).to_bytes(2, "little") + d for o, d in es)
    def closed_by(msgs, extra=()):
        lines = run(pb + list(extra) + [play(0, cap4=0)] + msgs + ["inst 0"])
        return insts(lines)[-1][0], len(msends(lines))
    check("the instance's first range spans [16, 407): its program at 64 and records at 16 and 400",
          insts(run(pb + [play(0), "inst 0"]))[0][5:7], [16, 407])
    check("a mode-19 write between two of its records closes it (one outcome-1 body); beside it, or an empty entry, does not",
          [closed_by([m19(75, bytes(4))]), closed_by([m19(110, bytes(4))]),
           closed_by(["msg " + (bytes([19]) + entries2((50, b""), (110, bytes(4)))).hex()])], [(0, 1), (1, 0), (1, 0)])
    check("a mode-12 write (v1) inside its first range closes it",
          closed_by(["msg " + (bytes([12]) + (300).to_bytes(2, "little") + (4).to_bytes(2, "little") + bytes(4)).hex()]), (0, 1))
    PS = prog(track([seg(WAIT, 2)], SELF, (40, 40, 4, 2)))
    lines = run(arm + [m19(16, PS), play(0, cap4=0x100), m19(0x100, bytes(4)), "inst 0", play(0, cap4=0x100), m19(0x101, bytes(4)), "inst 0"])
    check("a write over its capture range closes it; one past the range's end does not", [i[0] for i in insts(lines)], [0, 1])
    lines = run(arm + [m19(64, P3), "tick 5000", play(0), play(1, prog4=64, tag=7), "inst 0", "inst 1", "tick 5001", "msg " + kf,
                       "inst 0", "inst 1"])
    i4 = insts(lines)
    check("a live keyframe closes every instance, one outcome-1 body per drawing one, in slot order",
          ([i[0] for i in i4[2:]], msends(lines)), ([0, 0], [motion(1, 1, 5001, slot=0, tag=0x1234, crc=i4[0][9], drawn=1),
                                                            motion(2, 1, 5001, slot=1, tag=7, crc=i4[1][9], drawn=1)]))
    lines = run(arm + [play(0), "msg 1000", "msg " + (bytes([16, 1]) + bytes.fromhex(kf)).hex(), "inst 0", "msg 0b", "inst 0"])
    check("a self-test step's keyframe closes nothing; mode 11 ends every instance with no notify (a release point)",
          ([i[0] for i in insts(lines)], msends(lines)), ([1, 0], []))
    lines = run(arm + ["msg 1000", "tick 6000", "msg " + (bytes([16, 1]) + bytes([26, 0, 1, 34]) + bytes(14)).hex(), "dmg"])
    check("a PLAY in a self-test step is refused (8) by the step and sends its outcome-2 body",
          (dmg(lines)["refMode"], dmg(lines)["refReason"], msends(lines)), (26, 8, [motion(1, 2, 6000, slot=1, tag=0, reason=8)]))

    print("-- C1 F2a: RETARGET (§5.5, A.13)")
    PR = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(WAIT, 3), seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15, pref0=pref(5))], NONE, (12, 11, 16, 6)))
    lines = run(arm + [m19(16, PR), "tick 7000", play(0, P=(4, 0, 0, 0)), "px 10 11 20 1", "tick 7100", retarget(0, (8, 0, 0, 0)),
                       "px 10 11 20 1", "inst 0", "engos", "crc"])
    px, ins = pxs(lines), insts(lines)[0]
    check("a RETARGET of a drawing instance (a leading WAIT, then one DRAW) writes END with its new P (x 12 + 8 = 20), ordinal 1,"
          " T 11, t0 now, the flag set again; it presents, and that present draws step 1 (d 1, F2b)", (px, ins[:5], engos(lines)[2], presents(lines)),
          (["5" * 6 + "f" * 8 + "5" * 6, "5" * 10 + "f" * 8 + "5" * 2], [1, 11, 1, 1, 7100], 2, [3]))
    check("its END CRC follows the new END", ins[9], zlib.crc32(packed(px[1] if False else pxs(run(arm + [m19(16, PR), play(0, P=(8, 0, 0, 0)),
          "px 10 10 20 8"]))[0], 20, 8) + packed(pxs(run(arm + [m19(16, PR), play(0, P=(8, 0, 0, 0)), "px 12 11 16 6"]))[0], 16, 6)))
    one = prog(track([seg(DRAW, **dict(sd, pref0=pref(0)))], 2, (10, 10, 20, 8)))
    lines = run(arm + [m19(16, one), m19(500, REC), play(0, P=(4, 0, 0, 0)), "inst 0", retarget(0, (500, 0, 0, 0)), "inst 0"])
    check("a RETARGET's walk replaces the instance's first range (its P substitutes src: [16, 112) becomes [64, 2007))",
          [i[5:7] for i in insts(lines)], [[16, 112], [64, 2007]])
    bad = [prog(track([seg(FILL, 2, kind=5), seg(FILL, 2, kind=6)], 2, (10, 10, 20, 8))),
           prog(track([seg(FILL, 2, kind=5), seg(WAIT, 2)], 2, (10, 10, 20, 8))),
           prog(track([seg(WAIT, 2), seg(WAIT, 2)], 2, (10, 10, 20, 8)))]
    got = [refusals(arm + [m19(16, b), play(0)], [retarget(0)])[0] for b in bad]
    got += refusals(arm + [play(0), close(0)], [retarget(0)])
    check("a RETARGET of a program with two moving segments, a trailing WAIT or two WAITs (12); after a CLOSE (16)", got,
          refused(12, 3) + refused(16))

# ---- C1 F2b: the engine's clock (Damage FIRMWARE.md §5.2, §5.3, §5.8, §5.11; C1-decisions A.11, A.12) — from the text ----
def engine_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 record of level 15 at off4 4
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),     # T 8: the FILL track's area at level 5, and
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))   # the record 12 -> 16
    P3 = prog(track([seg(FILL, 2, kind=9)], 2, (200, 200, 10, 10)))  # T 2, apart from P1
    PT1 = prog(track([seg(FILL, 1, kind=9)], 2, (100, 100, 8, 4)))   # T 1: the PLAY's own present draws its last step
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
           "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, REC), m19(16, P1),
           m19(96, P3), m19(200, PT1)]
    def row(x):                                                       # P1's row y 11 over x 10..29 at the record's x
        return "5" * (x - 10) + "f" * 8 + "5" * (20 - (x - 10) - 8)
    # x at step j (§5.4, linear): 12 + ((4 * 4096 j / 8 + 2048) >> 12)
    X = {j: 12 + ((4 * (4096 * j // 8) + 2048) >> 12) for j in range(1, 9)}
    def val(lines, word): return [l.split()[1:] for l in lines if l.startswith(word + " ")]
    def plans(lines): return [[int(v) for v in x] for x in val(lines, "plan")]
    def wakes(lines): return [int(x[0]) for x in val(lines, "wake")]
    def stat(lines):
        e = [int(v) for v in val(lines, "engstat")[-1]]
        return dict(zip(["out", "frames", "folds", "seq", "owed", "us", "usSeen", "stale", "hint", "tries", "tryWait"], e))
    def cnt(lines): return [[int(v) for v in x[1:]] for x in val(lines, "cnt")]
    def ppx(lines): return [x[0] for x in val(lines, "ppx")]
    def insts(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("inst ")]
    def msends(lines): return [l for l in sends(lines) if l.split()[3][8:12] == "9207"]
    def gate(lines):
        c = [l.split() for l in lines if l.startswith("crc ")][-1]
        return tuple(int(v) for v in c[6].split("/"))
    def endcrc(lines): return insts(lines)[-1][9]
    hinted = "msg " + batch_hex(bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0]))
    elsewhere = "msg " + batch_hex(bytes([21]) + rect(300, 300, 8, 2) + bytes([3]))

    print("-- C1 F2b: the plan, a pure function (§5.2; A.21's reads cited in damage_motion.c)")
    S = lambda n, st, t0, P, T, d: f"engslot {n} {st} {t0} {P} {T} {d}"
    lines = run(["lens R", "tick 5000", "plan", S(0, 2, 1000, 34, 8, 8), S(1, 0, 1000, 34, 8, 1), "plan"])
    check("nothing drawing waits without limit (-1), a done or an empty slot included", plans(lines), [[0, -1, 0], [0, -1, 0]])
    lines = run(["lens R", "tick 1000", S(0, 1, 1000, 34, 8, 1), "tick 1034", "plan", S(0, 1, 1000, 34, 8, 2), "tick 1040", "plan",
                 "tick 1067", "plan", "tick 1068", "plan", "tick 1200", "plan", "tick 99999", "plan"])
    check("k > d is due now (act, one period); otherwise the next due time t0 + d·P less now (1068 - 1040 = 28, then 1); a due"
          " time already passed is due now (k 6 > d 2 at 1200); k is held at T", plans(lines),
          [[1, 34, 34], [0, 28, 0], [0, 1, 0], [1, 34, 34], [1, 34, 34], [1, 34, 34]])
    lines = run(["lens R", "tick 1000", S(0, 1, 1000, 34, 8, 8), "tick 1500", "plan", S(0, 1, 1000, 34, 8, 7), "plan"])
    check("d equal to T: nothing left to draw, no due time (a step past T is never planned): alone it waits without limit",
          plans(lines), [[0, -1, 0], [1, 34, 34]])
    lines = run(["lens R", "tick 1000", S(0, 1, 1000, 15, 8, 1), S(1, 1, 1000, 34, 8, 2), S(2, 1, 1000, 129, 8, 1), "tick 1040", "plan"])
    check("a slot whose P reads outside 16..128 is skipped (15 and 129 would be due now)", plans(lines), [[0, 28, 0]])
    lines = run(["lens R", "tick 1000", S(0, 1, 1000, 34, 8, 1), "engout 1", "tick 1034", "plan", S(1, 1, 1000, 20, 8, 1),
                 S(0, 1, 1000, 40, 8, 1), "tick 1100", "plan", "engout 0", "plan"])
    check("a refresh outstanding: no action, one period; the period is the smallest P among the due slots",
          plans(lines), [[0, 34, 34], [0, 20, 20], [1, 20, 20]])
    lines = run(["lens R", "tick 1000", S(0, 1, 1000, 34, 8, 2), S(1, 1, 1000, 50, 8, 1), "tick 1040", "plan"])
    check("the earliest due time of several (slot 1's 1050 before slot 0's 1068)", plans(lines), [[0, 10, 0]])
    walk = ["lens R", "tick 2147483000", "settings " + FC_RELEASE.hex(), "tick 4294967000", "settings " + FC_RELEASE.hex()]
    t0 = 2 ** 32 - 96
    lines = run(walk + [S(0, 1, t0, 34, 8, 3), "tick 4294967290", "plan", "tick 0", "plan", "tick 10", "plan"])
    check("the tick across 2^32: t0 = 2^32 - 96, d 3, step 4 due at t0 + 102 = 6 after the wrap: 12 ticks on from 2^32 - 6,"
          " 6 from 0; at 10 it is due; now - t0 unsigned, the wait signed", plans(lines), [[0, 12, 0], [0, 6, 0], [1, 34, 34]])

    print("-- C1 F2b: the thread's wake — the gate try, the queue put, the plan again (§5.2, §5.11 rows 4-6)")
    lines = run(arm + ["tick 1000", play(0), "ppx 10 11 20 1", "tick 1034", "dmg", "wake", "engstat", "dmg", "crc", "ppx 10 11 20 1",
                       "fpx 10 11 20 1", "px 10 11 20 1", "inst 0", "cnt 0", "tick 1040", "wake", "engstat"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    st = stat(lines[:[i for i, l in enumerate(lines) if l.startswith("engstat")][0] + 1])
    check("step 1 is drawn by the PLAY's own present (x 13 on the panel)", ppx(lines)[0], row(X[1]))
    check("a wake with step 2 due tries the gate with a wait of 0, queues an engine refresh whose present draws step 2 on the"
          " panel over the preserved frame (the shadow keeps END), counts it (field 32), and plans again: step 3 at 1068",
          (wakes(lines)[0], st["tries"], st["tryWait"], st["frames"], st["out"], ppx(lines)[1], [x[0] for x in val(lines, "fpx")][0],
           [x[0] for x in val(lines, "px")][0], insts(lines)[0][2], cnt(lines)[0]),
          (34, 1, 0, 1, 0, row(X[2]), row(X[2]), row(16), 2, [2, 0]))
    check("an engine refresh is not a Damage frame's transfer: fields 15/16 do not move; the gate taken by the try is given"
          " back by the display task", ((d[0]["presents"], d[0]["transferUs"]), (d[1]["presents"], d[1]["transferUs"]), gate(lines)[0] == gate(lines)[1]),
          ((d[0]["presents"], d[0]["transferUs"]), (d[0]["presents"], d[0]["transferUs"]), True))
    check("a wake with nothing due plans the next due time and tries nothing (1068 - 1040)", (wakes(lines)[1], stat(lines)["tries"]), (28, 1))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "gate busy 1", "wake", "engstat", "crc", "inst 0", "gate busy 0", "wake", "inst 0"])
    check("a failed try is a fold (33), the next wait one period, nothing queued; the next wake draws the step",
          (wakes(lines), stat(lines)["folds"], stat(lines)["frames"], stat(lines)["out"], [i[2] for i in insts(lines)]),
          ([34, 34], 1, 0, 0, [1, 2]))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "qfail 1", "wake", "engstat", "crc", "qfail 0"])
    check("a failed put is a fold, the mark cleared, the gate given back (takes = gives), the next wait one period",
          (wakes(lines), stat(lines)["folds"], stat(lines)["frames"], stat(lines)["out"], gate(lines)[0] == gate(lines)[1]),
          ([34], 1, 0, 0, True))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "gate null 1", "wake", "engstat", "gate null 0"])
    check("a null gate handle is not tried (the try would stop the part): a fold, one period",
          (wakes(lines), stat(lines)["tries"], stat(lines)["folds"]), ([34], 0, 1))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "hold 1", "wake", "engstat", "plan", "inst 0", "hold 0", "engstat", "inst 0"])
    st0 = stat(lines[:[i for i, l in enumerate(lines) if l.startswith("engstat")][0] + 1])
    check("a refresh queued and not yet through the copy hook keeps the mark: the plan waits one period and does not act;"
          " the copy hook clears it and draws the step", (wakes(lines), st0["out"], plans(lines), [i[2] for i in insts(lines)],
                                                         stat(lines)["out"]), ([34], 1, [[0, 34, 34]], [1, 2], 0))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "stalewake", "engstat"])
    check("a thread whose context the survival check refuses waits without limit and tries nothing",
          ([int(x[0]) for x in val(lines, "stalewake")], stat(lines)["tries"]), ([-1], 0))

    print("-- C1 F2b: the copy hook's draw (§5.3) — folds, the last step, the paths, the word")
    lines = run(arm + ["tick 1000", play(0), "tick 1170", "wake", "cnt 0", "engstat", "inst 0", "ppx 10 11 20 1"])
    check("a late wake draws step 6 and folds the 4 passed over (notify field 7, field 33); d 6", (cnt(lines), stat(lines)["folds"],
          insts(lines)[0][2], ppx(lines)), ([[2, 4]], 4, 6, [row(X[6])]))
    lines = run(arm + ["tick 1000", play(0), "tick 1300", "wake", "engstat", "inst 0", "cnt 0", "ppx 10 11 20 1", "tick 1400", "wake"])
    check("the last step: step T drawn whatever is passed over, the instance done, its notify (outcome 0, drawn + folded = T)"
          " sent by the refresh hook after the refresh; the stale mark set; then nothing to plan",
          (insts(lines)[0][:3], cnt(lines), ppx(lines), msends(lines), stat(lines)["stale"], wakes(lines)),
          ([2, 8, 8], [[2, 6]], [row(X[8])], [motion(1, 0, 1300, slot=0, tag=0x1234, drawn=2, folded=6, crc=endcrc(lines))], 1, [-1, -1]))
    lines = run(arm + ["tick 1000", play(0), "panel 0", "tick 1300", "wake", "engstat", "panel 1", "tick 1301", "refresh", "engstat"])
    st0 = stat(lines[:[i for i, l in enumerate(lines) if l.startswith("engstat")][0] + 1])
    check("a last step drawn with the panel off owes its notify (nothing is sent: the refresh is skipped, and the copy hook"
          " never sends); the next refresh — a stock one, a pass-through — sends it",
          (st0["owed"], len(msends(lines[:[i for i, l in enumerate(lines) if l.startswith("engstat")][0]])), msends(lines), stat(lines)["owed"]),
          (1, 0, [motion(1, 0, 1300, slot=0, tag=0x1234, drawn=2, folded=6, crc=endcrc(run(arm + ["tick 1000", play(0), "inst 0"])))], 0))
    lines = run(arm + ["tick 1000", play(2, prog4=96, tag=2), play(0, tag=1), "inst 0", "inst 2", "tick 1300", "wake"])
    check("two last steps in one present: two bodies, in slot order, the sequence taken in that order",
          msends(lines), [motion(1, 0, 1300, slot=0, tag=1, drawn=2, folded=6, crc=insts(lines)[0][9]),
                          motion(2, 0, 1300, slot=2, tag=2, drawn=2, folded=0, crc=insts(lines)[1][9])])
    lines = run(arm + ["panel 0", "tick 1000", play(0, tag=1), "inst 0", "tick 1300", "wake", play(0, tag=2), "inst 0", "panel 1",
                       "tick 1301", "refresh"])
    check("a slot played again before the refresh keeps the first body (the new PLAY closes a done instance: no notify)",
          (msends(lines), insts(lines)[1][0], insts(lines)[1][10]),
          ([motion(1, 0, 1300, slot=0, tag=1, drawn=2, folded=6, crc=insts(lines)[0][9])], 1, 2))
    lines = run(arm + ["panel 0", "tick 1000", play(0, prog4=200, tag=1), "tick 1001", play(0, prog4=200, tag=2), "inst 0", "engstat",
                       "panel 1", "refresh"])
    check("a second owed body for one slot replaces the first (sequence 1 never reaches the phone: a gap); a one-step program's"
          " last step is the PLAY's own present's", (msends(lines), stat(lines)["seq"], insts(lines)[0][:3]),
          ([motion(2, 0, 1001, slot=0, tag=2, drawn=1, folded=0, crc=insts(lines)[0][9])], 2, [2, 1, 1]))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "eng claim", "wake", "engstat", "inst 0", "eng letdown", "wake", "inst 0"])
    st0 = stat(lines)
    check("a copy hook that finds the word held folds (33), clears the outstanding mark, draws nothing and never waits; the"
          " thread plans again (due, nothing outstanding: one period) and the next wake draws",
          (wakes(lines), st0["folds"], st0["out"], st0["frames"], [i[2] for i in insts(lines)]), ([34, 34], 1, 0, 1, [1, 2]))
    lines = run(arm + ["tick 1000", play(0), "ppx 10 11 20 1", elsewhere, "ppx 10 11 20 1", "dmg", "tick 1034", elsewhere, "ppx 10 11 20 1",
                       "cnt 0"])
    check("a phone frame's present draws the instance's step again over the copied shadow (step 1, not END), and the next step"
          " when it is due", (ppx(lines), cnt(lines)), ([row(X[1]), row(X[1]), row(X[2])], [[2, 0]]))
    lines = run(arm + ["msg 0701", "tick 1000", play(0), hinted, "dmg", "tick 1034", hinted, "dmg", "tick 1300", hinted, "dmg",
                       hinted, "dmg", hinted, "dmg"])
    check("a present that draws a step goes whole: the hint is ignored (step drawn again, a new step, the last step); after a"
          " last step drawn by a phone frame the next present goes whole too (A.12), then the hint stands",
          [x["lastPath"] for x in (dmg([l]) for l in lines if l.startswith("dmg "))], [0, 0, 0, 0, 1])
    lines = run(arm + ["msg 0701", "tick 1000", play(0), "tick 1034", "eng claim", hinted, "dmg", "engstat", "eng letdown"])
    check("a phone frame whose copy hook finds the word held goes whole too (the copy put END where the panel shows step d;"
          " a partial refresh would send a mix), and folds", (dmg(lines)["lastPath"], stat(lines)["folds"]), (0, 1))
    lines = run(arm + ["tick 1000", play(0, prog4=200, tag=9), "inst 0"])
    check("a one-step PLAY: its own present draws the last step, and the notify follows that present's refresh (the refresh"
          " hook's stamped branch)", (msends(lines), insts(lines)[0][:3]),
          ([motion(1, 0, 1000, slot=0, tag=9, drawn=1, folded=0, crc=insts(lines)[0][9])], [2, 1, 1]))
    lines = run(arm + ["tick 1000", play(3, prog4=96), "eng plant", play(0), "inst 1", "tick 1034", "wake", "inst 0"])
    check("the copy hook skips a slot whose P reads outside 16..128 as the plan does (only a test door plants one: here P 0)",
          [i[:3] for i in insts(lines)], [[1, 0, 0], [1, 8, 2]])
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "fb 0", elsewhere, "fb 1", "inst 0", "engstat", "tick 1068", "wake"])
    check("the fb == 0 copy (the in-frame stock copy): every drawing instance turns done with no notify and nothing is drawn;"
          " nothing is planned after", (insts(lines)[0][:3], msends(lines), wakes(lines)), ([2, 8, 1], [], [-1]))
    lines = run(arm + ["tick 1000", play(0), "tick 91001", "wake", "inst 0", "engstat"])
    check("a lapse nothing has noticed: the engine refresh takes the stock path, the instance turns done with no notify, no"
          " wake follows (§5.6)", (wakes(lines), insts(lines)[0][:3], msends(lines)), ([-1], [2, 8, 1], []))
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "engout 1", "ctxslot 0", "refresh", "ctxslot 1", "engstat", "inst 0"])
    check("with no context the hook's stock path touches nothing (the mark and the instance as they were)",
          (stat(lines)["out"], insts(lines)[0][:3]), (1, [1, 8, 1]))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "engout 1", "refresh", "engstat"])
    check("with no PLAY accepted this boot (no thread) a present reads one word and writes nothing (the mark stands)",
          stat(lines)["out"], 1)
    t0 = 2 ** 32 - 50
    lines = run(["lens R", "tick 2147483000", "settings " + FC_RELEASE.hex(), f"tick {t0}"] + arm[2:] + [play(0), "tick 20", "wake", "inst 0",
                "ppx 10 11 20 1"])
    check("across the tick's wrap the copy hook's k is unsigned too: 70 ticks after t0 = 2^32 - 50 it draws step 3",
          (insts(lines)[0][2], ppx(lines)), (3, [row(X[3])]))

    print("-- C1 F2b: telemetry 30-34 (§5.8, A.11)")
    def tel(lines, nums):
        pkg = bytes.fromhex([l for l in sends(lines) if "fa06" in l][-1].split()[3])
        def varint_at(b, i):
            v = sh = 0
            while True:
                x, i = b[i], i + 1
                v |= (x & 0x7F) << sh; sh += 7
                if not x & 0x80: return v, i
        n, i = varint_at(pkg, 6)
        body, i, out = pkg[i:i + n], 0, {}
        while i < len(body):
            tag, i = varint_at(body, i)
            v, i = varint_at(body, i)
            out[tag >> 3] = v
        return [out.get(k) for k in nums]
    F = list(range(30, 35))
    lines = run(arm[:3] + ["settings " + control(OP_TELEMETRY, 1).hex()])
    a = tel(lines, F)
    lines = run(arm + ["tick 1000", play(0), "tick 1170", "wake", "settings " + control(OP_TELEMETRY, 2).hex()])
    b = tel(lines, F)
    lines += []
    lines = run(arm + ["tick 1000", play(0), "tick 1170", "wake", "tick 1300", "gate busy 1", "wake", "gate busy 0", "wake",
                       "settings " + control(OP_TELEMETRY, 3).hex()])
    c = tel(lines, F)
    check("30 the open (0-3) and drawing (4-7) slots and the thread (8) · 31 the last sequence · 32 the thread's puts · 33 the"
          " folds · 34 the last step µs, sent only once a step was drawn this boot (0 here: the host's cycle counter moves only"
          " in the panel transfer)", [a, b, c], [[0, 0, 0, 0, None], [0x111, 0, 1, 4, 0], [0x101, 1, 2, 4 + 1 + 1, 0]])

# ---- C1 FX1: the lead's rulings on the meeting (C1-R1-decisions, 2026-11-15) — each from the ruling's text ----
def fx1_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 record of level 15 at off4 4
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),     # T 8: the FILL track's area at level 5, and
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))   # the record 12 -> 16
    P3 = prog(track([seg(FILL, 2, kind=9)], 2, (200, 200, 10, 10)))  # T 2, apart from P1
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
           "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, REC), m19(16, P1), m19(96, P3)]
    def row(x): return "5" * (x - 10) + "f" * 8 + "5" * (20 - (x - 10) - 8)   # P1's row y 11 over x 10..29
    def val(lines, word): return [l.split()[1:] for l in lines if l.startswith(word + " ")]
    def ppx(lines): return [x[0] for x in val(lines, "ppx")]
    def pxs(lines): return [x[0] for x in val(lines, "px")]
    def insts(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("inst ")]
    def msends(lines): return [l for l in sends(lines) if l.split()[3][8:12] == "9207"]
    def presents(lines): return [int(l.split()[4]) for l in lines if l.startswith("crc ")]
    def paths(lines): return [dmg([l])["lastPath"] for l in lines if l.startswith("dmg ")]
    def refs(lines): return [(dmg([l])["refMode"], dmg([l])["refReason"]) for l in lines if l.startswith("dmg ")]
    hinted = "msg " + batch_hex(bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0]))
    elsewhere9 = "msg " + (bytes([9]) + rect(300, 300, 8, 2) + rect(300, 310, 8, 2)).hex()   # v1 mode 9: no lease check

    print("-- C1 FX1 item 1: an accepted CLOSE presents; a CLOSE that ends an open instance marks the panel stale")
    lines = run(arm + ["tick 1000", play(0), "tick 1034", "wake", "ppx 10 11 20 1", "crc", "tick 1040", close(0), "ppx 10 11 20 1",
                       "crc", "dmg"])
    check("a CLOSE alone of an instance drawing step 2 presents: the panel shows the shadow's END (x 16), whole, not the"
          " mid-motion step (x 13) the phone no longer expects", (ppx(lines), presents(lines)[1] - presents(lines)[0], paths(lines)),
          ([row(13), row(16)], 1, [0]))
    lines = run(arm + ["msg 0701", "msg " + kf, "tick 1000",
                       "msg " + batch_hex(bytes([26, 2, 3]), bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0])), "dmg"])
    check("a CLOSE of an empty slot ends nothing and marks nothing: the hinted batch it rides in keeps its hint (partial)",
          paths(lines), [1])

    print("-- C1 FX1 item 8: an unknown mode-26 sub — 3 bytes (else 1), then 12; no slot in its body")
    # C2: an unknown sub is 6..255 on a bit-10 build (FIRMWARE.md §6.5), so the subs here are 0x40 and 0x41 (were 3 and 5)
    lines = run(arm + ["tick 1100", "msg 1a40", "dmg", "msg 1a40ff", "dmg", "msg 1a41ff0000", "dmg", "msg 1aff00", "dmg"])
    check("sub 0x40 in 2 bytes (1), sub 0x40 in 3 (12), sub 0x41 in 5 (1), sub 255 in 3 (12); each body outcome 2 with no slot",
          (rcs(lines)[-4:], refs(lines), msends(lines)),
          ([-1] * 4, [(26, 1), (26, 12), (26, 1), (26, 12)],
           [motion(1, 2, 1100, reason=1), motion(2, 2, 1100, reason=12), motion(3, 2, 1100, reason=1), motion(4, 2, 1100, reason=12)]))

    print("-- C1 FX1 item 9: RETARGET's shape right after 16, from the instance's validated program; [W], [X], [W, X] only")
    sd = dict(src=4, xL=12, y=11, lvl0=15, lvl1=15)
    two = prog(track([seg(DRAW, 4, **sd, pref0=pref(0)), seg(DRAW, 4, **sd)], 2, (10, 10, 20, 8)))
    wonly = prog(track([seg(WAIT, 4)], 2, (200, 300, 10, 10)))
    lines = run(arm + [m19(200, two), play(0, prog4=200, P=(4, 0, 0, 0)), "tick 1200", retarget(0, (999, 0, 0, 0)), "dmg", "inst 0",
                       m19(300, wonly), play(1, prog4=300), retarget(1), "inst 1"])
    check("a two-move program whose new P (src 999) would also fail the walk (5) is refused for its shape (12), the walk not"
          " run; the instance as it was; a [WAIT] alone retargets (ordinal 1)",
          (rcs(lines)[-5:], refs(lines), insts(lines)[0][:4], insts(lines)[1][:4]),
          ([0, -1, 0, 0, 0], [(26, 12)], [1, 8, 1, 0], [1, 4, 1, 1]))
    three = [prog(track([seg(WAIT, 2), seg(DRAW, 4, **sd), seg(WAIT, 2)], 2, (10, 10, 20, 8))),
             prog(track([seg(WAIT, 2), seg(WAIT, 2), seg(DRAW, 4, **sd)], 2, (10, 10, 20, 8))),
             prog(track([seg(WAIT, 2)], 2, (200, 300, 10, 10)), track([seg(DRAW, 4, **sd), seg(DRAW, 4, **sd)], 2, (10, 10, 20, 8)))]
    got = [refs(run(arm + [m19(200, b), play(0, prog4=200), retarget(0), "dmg"]))[-1] for b in three]
    check("three segments — [W, X, W] (a trailing WAIT), [W, W, X] — and a second track [X, X] behind a [W] are refused (12)",
          got, [(26, 12)] * 3)

    print("-- C1 FX1 item 20: the rows only one side stated")
    P2 = prog(track([seg(FILL, 2, kind=9)], 2, (25, 12, 10, 4)))       # meets P1's area
    P4 = prog(track([seg(FILL, 2, kind=9)], 2, (14, 14, 4, 2)))        # meets P1's, not P2's
    lines = run(arm + [m19(64, P2), m19(300, P4), "tick 2000", play(3, prog4=64, tag=3), play(1, prog4=300, tag=1), "inst 1", "inst 3",
                       "tick 2001", play(0, tag=9), "inst 1", "inst 3"])
    i5 = insts(lines)
    check("a PLAY's own closes run in one pass in slot order: slot 1, then slot 3 (sequence 1, 2), whatever order they opened in",
          ([i[0] for i in i5[2:]], msends(lines)), ([0, 0], [motion(1, 1, 2001, slot=1, tag=1, drawn=1, crc=i5[0][9]),
                                                         motion(2, 1, 2001, slot=3, tag=3, drawn=1, crc=i5[1][9])]))
    PLV = prog(track([seg(REVEAL, 2, kind=3, src=9, xL=100, xR=104, y=100, dxL=4, dxR=6, dy=2)], 0, (96, 96, 24, 12), (100, 96, 24, 12)))
    lv = [pxs(run([c.replace("lens R", "lens " + s) for c in arm] + [m19(400, PLV), play(0, prog4=400), "px 96 100 24 1",
                                                                     "px 100 100 24 1"])) for s in "LR"]
    check("a level source's width on a per-lens track is dxL (4) on both lenses, not dxR (6): LEFT at x 100, RIGHT at x 104",
          [lv[0][0], lv[1][1]], ["0000" + "9999" + "0" * 16] * 2)
    lines = run(arm + ["tick 1000", play(0), "tick 91001", elsewhere9, "inst 0", "dmg"])
    check("the direct path draws only under a live lease: a v1 frame (mode 9, no lease check) after a lapse nothing has noticed"
          " draws no step; the drawing instance turns done with no notify (d stays 1), as on the stock path (§5.6)",
          (insts(lines)[0][:3], msends(lines)), ([2, 8, 1], []))
    lines = run(arm + ["msg 0701", "msg " + kf, "tick 1000", play(0), "tick 90999", "hold 1", hinted, "tick 91001", "hold 0", "dmg",
                       "inst 0"])
    check("a hinted frame whose copy hook finds the lease lapsed turns the drawing instance done and goes whole: the copy put"
          " END where the panel shows step d", (paths(lines), insts(lines)[0][:3]), ([0], [2, 8, 1]))
    lines = run(arm + ["tick 1000", play(3, prog4=96, tag=3), play(0, tag=9), "tick 1034", "inst 0", "inst 3",
                       "msg " + batch_hex(bytes([26, 2, 0]), bytes([21]) + rect(300, 300, 8, 2) + bytes([3])), "inst 3"])
    i6 = insts(lines)
    check("the order of sends within one message is the host's: the refresh hook's owed body (slot 3's last step, drawn by the"
          " batch's present, sequence 2) before the ui_task's (the CLOSE's, sequence 1), sent at the end of image_worker",
          (i6[2][:3], msends(lines)), ([2, 2, 2], [motion(2, 0, 1034, slot=3, tag=3, drawn=2, crc=i6[1][9]),
                                                    motion(1, 1, 1034, slot=0, tag=9, drawn=1, crc=i6[0][9])]))

    print("-- C1 FX1 items 2, 3, 4, 10: the C's readings, ruled as contract text, pinned here as well")
    PR = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(WAIT, 3), seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15, pref0=pref(5))], NONE, (12, 11, 16, 6)))
    lines = run(arm + [m19(16, PR), "tick 1000", play(0, P=(4, 0, 0, 0)), "tick 1238", "wake", "inst 0", "ppx 10 11 20 1",
                       retarget(0, (8, 0, 0, 0)), "ppx 10 11 20 1", "tick 1272", "wake", "ppx 10 11 20 1", "tick 1340", "wake",
                       "ppx 10 11 20 1"])
    check("item 2: after a RETARGET a leading WAIT runs again holding the state this lens last drew (x 15 at step 8), then the"
          " track moves from it to the new final state (x 20: step 4 at x 16), not from the program's start (x 12)",
          (insts(lines)[0][2], ppx(lines)), (8, [row(15), row(15), row(15), row(16)]))
    tb = m19(0x100, table(1024, 4096))                                 # a valid table of n 2 at byte 1024
    e3 = [refs(run(arm + [m19(0x100, table(1024, 2048, 4096)), m19(200, prog(track([seg(FILL, 2, kind=5, ease=2, table=0x100)], 2,
                                                                                (10, 10, 20, 8)))), play(0, prog4=200), "dmg"])),
          refs(run(arm + [m19(200, prog(track([seg(WAIT, 2, ease=2, table=0x3FFF)], 2, (10, 10, 20, 8)))), play(0, prog4=200), "dmg"])),
          refs(run(arm + [m19(200, prog(track([seg(WAIT, 2, ease=3)], 2, (10, 10, 20, 8)))), play(0, prog4=200), "dmg"]))]
    lines = run(arm + [tb, m19(200, prog(track([seg(WAIT, 2, ease=2, table=0x100)], 2, (10, 10, 20, 8)))), play(0, prog4=200), "inst 0"])
    check("item 3: ease is checked on every segment and ease 2 names a table whatever the verb: a FILL's table of n 3 for 2"
          " steps (5), a WAIT's table past the cache (5), a WAIT's ease 3 (5); a WAIT's valid table is in the first range"
          " [800, 1030)", ([r[-1] for r in e3], insts(lines)[0][5:7]), ([(26, 5)] * 3, [800, 1030]))
    z = zlib.compress(bytes(4))
    lines = run(arm + ["msg " + batch_hex(bytes([25, 0x78])), "dmg", "msg " + batch_hex(bytes([26, 0])), "dmg", "msg 1000",
                       "msg " + (bytes([16, 1, 25, 0x78])).hex(), "dmg", "msg " + (bytes([16, 1, 26, 0])).hex(), "dmg",
                       "msg " + (bytes([16, 1, 26])).hex(), "dmg"])
    check("item 4: inside a batch or a step the container's list decides first whatever the length: a 2-byte mode 25 in a batch"
          " (8, the batch's byte); a 2-byte mode 26 in a batch is the batch's to carry (its own length, 1); in a step a 2-byte"
          " mode 25, a 2-byte and a 1-byte mode 26 (8, the message's byte)", refs(lines), [(8, 8), (26, 1), (25, 8), (26, 8), (26, 8)])
    # a 2x overshoot table (E[1] 8192): the program's own levels stay in 0..15 (12 passes), the restart path's do not
    PO = prog(track([seg(DRAW, 2, src=4, xL=12, y=11, lvl0=15, lvl1=0, ease=2, table=0x100, pref0=pref(10))], 7, (10, 10, 20, 8)))
    lines = run(arm + [m19(0x100, table(8192, 4096)), m19(200, PO), "tick 1000", play(0, prog4=200, P=(10, 0, 0, 0)),
                       retarget(0, (12, 0, 0, 0)), "ppx 10 11 20 1", "inst 0"])
    up = (rcs(lines)[-1], ppx(lines), insts(lines)[0][:4])
    PS2 = prog(track([seg(DRAW, 2, kind=2, xL=10, y=10, lvl0=0, lvl1=0, ease=2, table=0x100, pref0=pref(10))], 7, (10, 10, 20, 8)))
    lines = run(arm + [m19(0x100, table(8192, 4096)), m19(200, PS2), "msg " + (bytes([21]) + rect(10, 10, 20, 8) + bytes([8])).hex(),
                       "tick 1000", play(0, prog4=200, cap4=0x200, P=(5, 0, 0, 0)), retarget(0, (2, 0, 0, 0)), "ppx 10 11 20 1"])
    check("item 10: a RETARGET whose overshoot takes a level out of 0..15 on its restart path is clamped, not wrapped: from"
          " level 5 toward 12 the 2x table gives 19, drawn at 15 (19's low four bits draw the record at 3); from level 10 toward"
          " 2 it gives -6, drawn at 0 (a capture of level 8 drawn through -6's bits, inverse at 10, reads 4)",
          (up, rcs(lines)[-1], ppx(lines)), ((0, ["77" + "f" * 8 + "7" * 10], [1, 2, 1, 1]), 0, ["0" * 20]))

# ---- C1 FX3: the lead's rulings on review pass 1 (C1-R2-decisions, 2026-11-15 night) — each from the ruling's text ----
def fx3_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # FX1's: an 8x4 record of level 15 at off4 4
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
           "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, REC), m19(16, P1)]
    def val(lines, word): return [l.split()[1:] for l in lines if l.startswith(word + " ")]
    def ppx(lines): return [x[0] for x in val(lines, "ppx")]
    def insts(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("inst ")]
    def paths(lines): return [dmg([l])["lastPath"] for l in lines if l.startswith("dmg ")]
    def refs(lines): return [(dmg([l])["refMode"], dmg([l])["refReason"]) for l in lines if l.startswith("dmg ")]
    def caches(lines): return [(dmg([l])["cache"], dmg([l])["gen"]) for l in lines if l.startswith("dmg ")]
    def frees(lines): return [int(l.split()[1]) for l in lines if l.startswith("heap ")]
    def alive(lines): return [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("alive ")]
    tel = lambda *a, **k: f"send 1 9 {telemetry(*a, **k).hex()}"
    hinted = "msg " + batch_hex(bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0]))   # FX1's, apart from P1

    print("-- C1 FX3 A-N1: mode 25 checks the lease again after its inflate, before the list write allocates (3)")
    lst = b"".join(o.to_bytes(2, "little") + len(d).to_bytes(2, "little") + d for o, d in ((4, bytes(range(100))), (200, bytes(range(37, 74)))))
    zw = "msg " + (bytes([25]) + zlib.compress(lst)).hex()
    a25 = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    w19 = m19(512, bytes(4))
    # the lease (acquired at 1000) lapses at 91,000; `inflatelapse` moves the tick there inside the inflate and runs the
    # check as another task would, so the release point lands between mode 25's first check and its list write
    lines = run(a25 + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex(), "inflatelapse 91001", zw, "dmg"])
    l2 = run(a25 + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex(), w19, "dmg", "inflatelapse 91001", zw, "dmg"])
    l3 = run(a25 + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE | FLAG_CACHE_KEEP).hex(), w19, "dmg",
                    "inflatelapse 91001", zw, "dmg"])
    check("a lapse noticed during mode 25's inflate: the list write is refused (3) and allocates no cache with no lease — with"
          " no cache yet; with one, which the lapse freed; and with CACHE_KEEP latched the kept cache is not written (gen stays 1)",
          [(rcs(x)[-1], refs(x)[-1], caches(x)) for x in (lines, l2, l3)],
          [(-1, (25, 3), [(0, 0)]), (-1, (25, 3), [(1, 1), (0, 1)]), (-1, (25, 3), [(1, 1), (1, 1)])])

    print("-- C1 FX5 A-N8: mode 25 checks DRAW2 and ZWRITE again after its inflate, after the lease (9, then 15)")
    # through the inflate door: the settings task handles an FB_RELEASE and a fresh FB_ACQUIRE while the ui_task
    # inflates (review pass 2 finding 8), so the lease re-check passes with a session that armed nothing; or a
    # FLAGS_SET that leaves DRAW2 and drops ZWRITE. An acquire while the lease is held is a renewal (the control).
    fsz = "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex()
    fszk = "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE | FLAG_CACHE_KEEP).hex()
    reacq = f"inflatelapse 1000 {FC_RELEASE.hex()} {FC_ACQUIRE.hex()}"
    runs = [run(a25 + [fsz, reacq, zw, "dmg"]),
            run(a25 + [fsz, w19, "dmg", reacq, zw, "dmg"]),
            run(a25 + [fszk, w19, "dmg", reacq, zw, "dmg"]),
            run(a25 + [fsz, "inflatelapse 1000 " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), zw, "dmg"]),
            run(a25 + [fsz, "inflatelapse 1000 " + FC_ACQUIRE.hex(), zw, "dmg"])]
    check("a release and a fresh acquire during mode 25's inflate: the list write is refused 9 (DRAW2, after the lease) and"
          " allocates nothing — with no cache yet; with one, which the release freed; with CACHE_KEEP latched the kept"
          " cache is not written (gen stays 1); a FLAGS_SET of DRAW2 alone during it: refused 15 (ZWRITE); a renewal"
          " during it: written (gen 1)",
          [(rcs(x)[-1], refs(x)[-1] if rcs(x)[-1] else None, caches(x)) for x in runs],
          [(-1, (25, 9), [(0, 0)]), (-1, (25, 9), [(1, 1), (0, 1)]), (-1, (25, 9), [(1, 1), (1, 1)]),
           (-1, (25, 15), [(0, 0)]), (0, None, [(1, 1)])])
    print("-- C1 FX3 R2 B: every close of an open instance sets the stale mark (close-on-meet, a live keyframe)")
    # the instance draws step 2 (T 8) when the close lands; nothing else draws after it, so only the mark makes the next
    # hinted batch go whole; the batch after that keeps its hint (the mark is spent)
    lines = run(arm + ["msg 0701", "msg " + kf, "tick 1000", play(0), "tick 1034", "wake", m19(8, bytes(4)), "inst 0",
                       hinted, "dmg", hinted, "dmg"])
    check("a cache write that meets a drawing instance's first range ([16, 156): a mode 19 at [32, 36)) closes it and marks the"
          " panel stale: the hinted batch after it, with nothing else drawing, goes whole; the next keeps its hint",
          (insts(lines)[-1][0], paths(lines)), (0, [0, 1]))
    kfb = bytes.fromhex(kf)
    lines = run(arm + ["msg 0701", "msg " + kf, "tick 1000", play(0), "tick 1034", "wake",
                       "msg " + batch_hex(kfb, bytes([24, 0, 0, 1, 0])), "inst 0", "dmg", hinted, "dmg"])
    check("a live keyframe in a hinted batch closes the drawing instance and marks the panel stale: that batch goes whole"
          " although it carries a hint (a keyframe alone goes whole anyway); the next keeps its hint",
          (rcs(lines)[-2:], insts(lines)[-1][0], paths(lines)), ([0, 0], 0, [0, 1]))

    print("-- C1 FX3: the extent's lower clamp on a RETARGET's restart path (FX2's list)")
    # Not reachable as built: with the program's values checked for every P (12), a restart from a drawn extent stays
    # >= 0 (the build report gives the bound). The table is changed under the open instance by `cachepoke` — a planted
    # state, since a cache write closes what it meets — so the restart from the drawn extent 6 toward F 1 through E 6143
    # gives -1; clamped, the drawn state is 0, and a second RETARGET (the table put back, F 8) moves from 0: two rows at
    # step 1 (from -1 it would be one)
    PRV = prog(track([seg(REVEAL, 3, kind=3, src=9, xL=12, y=10, dxL=6, dy=8, ease=2, table=0x100, pref0=pref(8))], 2,
                     (10, 10, 20, 8)))
    ta, tb = table(1024, 3072, 4096), table(6143, 6143, 4096)
    lines = run(arm + [m19(0x100, ta), m19(200, PRV), "tick 1000", play(0, prog4=200, P=(8, 0, 0, 0)), "tick 1034", "wake",
                       "tick 1040", "cachepoke 1024 " + tb.hex(), retarget(0, (1, 0, 0, 0)), "cachepoke 1024 " + ta.hex(),
                       retarget(0, (8, 0, 0, 0)), "ppx 10 10 20 1", "ppx 10 11 20 1", "inst 0"])
    src_row = "22" + "9" * 6 + "2" * 12
    check("a RETARGET whose restart path takes a REVEAL's extent below 0 (a planted table) draws it at 0: the next RETARGET"
          " moves from 0, two rows at step 1", (rcs(lines)[-3:], ppx(lines), insts(lines)[0][:4]),
          ([0, 0, 0], [src_row, src_row], [1, 3, 1, 2]))

    print("-- C1 FX3 A-S2: the survival check at the tick's wrap, as built today (C1-R2: a later change is seen)")
    G = 0xC0000000 + 1000                                              # the last get, past 2^31 ticks of uptime
    wrap = lambda d: str((G + d) & 0xFFFFFFFF)
    base = ["lens R", "tick " + str(G), "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), w19]
    edge = run(base + ["tick " + wrap(1 << 31), "alive " + str(G)])
    lines = run(base + ["heap", "tick " + wrap((1 << 31) + 1), "alive " + str(G), "settings " + control(OP_TELEMETRY, 9).hex(),
                        "heap"])
    check("2^31 ticks after the last get (the counter wrapped in between) a live context is still live: kept, get writes its"
          " record", alive(edge), [[1, 1, 1, 0, (G + (1 << 31)) & 0xFFFFFFFF]])
    check("one tick more and the live context reads as stale: peek and its twin refuse it, get makes a new one with this"
          " boot's record and writes nothing into the old block; the new one starts clean (no lease, flags, cache or"
          " generation) and the old one is not followed: its cache is not freed",
          (alive(lines), sends(lines)[-1], frees(lines)[1] - frees(lines)[0]),
          ([[0, 0, 0, 1, (G + (1 << 31) + 1) & 0xFFFFFFFF]], tel(9, (G + (1 << 31) + 1) & 0xFFFFFFFF, 0, 0, 0, 1), 0))

# ---- C1 instruments: the guards tools/mutate.py's sweep found that no gate pinned (each test names its site) ----
# ---- C4 F3: PULSE, mode 26 sub 9 (Damage FIRMWARE.md §8.6, §8.7, §8.10) — written from the contract text ----
# The pins §8.10 gives to a host test (the thread at first use, the stock gate, the generation's retry, telemetry 42-43)
# and, until K1's v6-pulse-* inputs exist, each of those vectors' subjects (play, replace, release, fail). Every expected
# level below is worked by hand from §8.6: b = 50 (the harness's start), T0 = 1100, grid 32, a beat 512 ticks. The
# generation byte reads 4 after `arm`: its FB_ACQUIRE is a fresh acquire, two release points (each clears: + 2).
FLAG_PULSE = 0x0080                                     # C4 F3 (FIRMWARE.md §8.7)
def pulse(t0=100, period=512 * 256, count=2, depth=20, attack=64, decay=128):
    return bytes([26, 9]) + struct.pack("<iIHbBH", t0, period, count, depth, attack, decay)

def pulse_checks(check, kf):
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
           "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_PULSE).hex(), "msg " + kf]
    P = lambda **kw: "msg " + pulse(**kw).hex()
    def val(lines, word): return [l.split()[1:] for l in lines if l.startswith(word + " ")]
    def ps(lines): return [[int(v) for v in x] for x in val(lines, "pulse")]   # COUNT GEN MARK LAST HASDUE DUE POSTS T0 ...
    def plans(lines): return [[int(v) for v in x] for x in val(lines, "plan")]
    def engos(lines): return [[int(v) for v in x] for x in val(lines, "engos")]
    def refs(lines): return [(dmg([l])["refMode"], dmg([l])["refReason"]) for l in lines if l.startswith("dmg ")]
    def msends(lines): return [l for l in sends(lines) if l.split()[3][8:12] == "9207"]   # field 114's tag
    def per_wake(lines):
        """The levels posted at each wake, in order (each "bright" line comes before its wake's answer)."""
        out, cur = [], []
        for l in lines:
            if l.startswith("bright "): cur.append(int(l.split()[1]))
            elif l.startswith("wake "): out.append(cur); cur = []
        return out
    def tels(lines, nums): return [tel1(l, nums) for l in sends(lines) if "fa06" in l]
    def tel(lines, nums): return tels(lines, nums)[-1]
    def tel1(line, nums):
        pkg = bytes.fromhex(line.split()[3])
        def varint_at(b, i):
            v = sh = 0
            while True:
                x, i = b[i], i + 1
                v |= (x & 0x7F) << sh; sh += 7
                if not x & 0x80: return v, i
        n, i = varint_at(pkg, 6)
        body, i, out = pkg[i:i + n], 0, {}
        while i < len(body):
            tag, i = varint_at(body, i)
            v, i = varint_at(body, i)
            out[tag >> 3] = v
        return [out.get(k) for k in nums]
    T = lambda n: "settings " + control(OP_TELEMETRY, n).hex()

    print("-- C4 F3: PULSE (§8.6): the thread at first use, as a PLAY's (§8.10's host pin)")
    lines = run(arm + [P(), "engos", "pulse"])
    check("a PULSE as a boot's first engine message makes the flags and the thread (flags first, once) and gives the wake",
          (rcs(lines)[-1], engos(lines)[-1][:3], ps(lines)[-1][0]), (0, [1, 1, 1], 2))
    lines = run(arm + ["engnull 1", P(), "dmg", "pulse", "engos", "engnull 0", P(), "engos", "pulse"])
    check("a null flags handle refuses it (11) and changes no schedule; the next PULSE makes both",
          (rcs(lines)[-2:], refs(lines)[-1], ps(lines)[0][:2], engos(lines)[0][:3], engos(lines)[1][:3], ps(lines)[1][:2]),
          ([-1, 0], (26, 11), [0, 4], [1, 0, 0], [2, 1, 1], [2, 6]))
    lines = run(arm + ["engnull 2", P(), "dmg", "pulse", "engos", "engnull 0", P(), "engos", "pulse"])
    check("a null thread handle refuses it (11) and changes no schedule, the flags it made kept; the next PULSE makes the thread",
          (rcs(lines)[-2:], refs(lines)[-1], ps(lines)[0][:2], engos(lines)[0][:3], engos(lines)[1][:3], ps(lines)[1][:2]),
          ([-1, 0], (26, 11), [0, 4], [1, 1, 0], [1, 2, 1], [2, 6]))

    print("-- C4 F3: the timeline, the post rule and the plan (v6-pulse-play's subjects)")
    lines = run(arm + [T(1), P(), "wake", "plan", "tick 1100", "wake", "tick 1132", "wake", "wake", "tick 1164", "wake",
                       "tick 1200", "wake", "tick 1300", "wake", "plan", "tick 1612", "wake", "tick 1644", "wake",
                       "tick 1900", "wake", "plan", "pulse", T(2)])
    check("a two-beat swell (depth 20, attack 64, decay 128): before T0 nothing (due T0: W 100); on T0 env 0; 55 and 60 on"
          " the grid, a second wake at one point posts nothing, a late wake off the grid evaluates its latest point (57);"
          " between swells b (50) once, then due at the next beat (W 312); the second swell; past the end the restore (b)"
          " once and no due time (W -1)",
          (per_wake(lines), plans(lines), ps(lines)[-1][:7]),
          ([[], [], [55], [], [60], [57], [50], [], [55], [50]], [[0, 100, 0], [0, 312, 0], [0, -1, 0]], [2, 6, 0, 50, 0, 0, 6]))
    check("telemetry 42 (the last level posted, 0 before any) and 43 (the posts since boot) are always sent (the arm's"
          " FLAGS_SET echo, before the PULSE, and after its six posts)", tels(lines, [42, 43]), [[0, 0], [0, 0], [50, 6]])
    lines = run(arm + ["msg " + batch_hex(pulse()), "pulse", "tick 1132", "wake"])
    check("a PULSE inside a batch is taken and gives the wake (55 at 1132)",
          (rcs(lines)[-1], ps(lines)[0][:2], per_wake(lines)), (0, [2, 6], [[55]]))
    lines = run(arm + ["brightness 100", P(depth=-20, count=1), "tick 1132", "wake", "tick 1164", "wake", "tick 1196", "wake",
                       "tick 1300", "wake", "wake"])
    check("a dip at brightness 100 (depth -20): 90, 80, 85 (the decay), then the restore 100 once at the end",
          per_wake(lines), [[90], [80], [85], [100], []])
    lines = run(arm + ["brightness 2", P(depth=-20, count=1), "tick 1132", "wake", "tick 1164", "wake", "tick 1300", "wake",
                       "brightness 100", P(t0=0, depth=20, count=1), "tick 1332", "wake", "tick 1364", "wake"])
    check("a dip at 2 posts nothing (2 - 2/4·env stays 2), and a swell at 100 posts nothing (capped at 100)",
          per_wake(lines), [[], [], [], [], []])
    for b in (0, 1):
        lines = run(arm + [f"brightness {b}", P(depth=-20, count=1), "tick 1132", "wake", "tick 1164", "wake", "tick 1196",
                           "wake", "tick 1300", "wake", "wake"])
        check(f"F3X (V20): a dip with the stock byte at {b} (outside 2..100; the byte is stock's) is floored at 2: it posts 2"
              f" once, holds it, then the restore posts {b} once at the end", per_wake(lines), [[2], [], [], [b], []])
    lines = run(arm + [P(), "wake", "tick 1050", "plan", "engslot 0 1 1040 34 10 1", "plan", "engslot 0 1 1050 100 10 1", "plan",
                       "engslot 0 0 0 0 0 0", "tick 1150", "plan"])
    check("W with a schedule (Pulse due at T0 1100): its part is the due time less the step's clock (50 at 1050); with a"
          " drawing instance the earlier of the two (the instance's 24, then Pulse's 50 before the instance's 100); 0 once"
          " Pulse's time has passed (1150)", [p[:2] for p in plans(lines)], [[0, 50], [0, 24], [0, 50], [0, 0]])

    lines = run(arm + [P(), "tick 1132", "wake", "tick 1300", "wake", "tick 1900", "wake", "plan",
                       f"tick {1100 + (1 << 24) + 40}", "wake", "plan"])
    check("the end is decided first: a wake 2^24 ticks after an ended schedule (where 256·u would no longer fit u32) posts"
          " nothing and gives Pulse no due time (W -1, never a time already passed)",
          (per_wake(lines)[-1], [p[:2] for p in plans(lines)]), ([], [[0, -1], [0, -1]]))

    print("-- C4 F3: the stock gate (§8.6; §8.10's host pin: the gate's failing branch)")
    lines = run(arm + [P(), "tick 1132", "wake", "stockgate 0", "tick 1164", "wake", "pulse", T(3), "stockgate 1", "wake",
                       "msg " + pulse(count=0).hex(), "stockgate 2", "wake", "pulse", "stockgate 1", "wake", "pulse", T(4)])
    check("while the stock display thread's byte is not 1 a wake posts nothing and changes neither the mark nor the last level"
          " (60 held back, then posted with the gate back); a count 0's restore held back by a closing gate (2) keeps the"
          " mark, and the next evaluation with the gate back posts b once",
          (per_wake(lines), [p[2:4] for p in ps(lines)], tels(lines, [42, 43])),
          ([[55], [], [60], [], [50]], [[1, 55], [1, 60], [0, 50]], [[0, 0], [55, 1], [50, 3]]))

    print("-- C4 F3: the generation's retry (§8.6; §8.10's host pin: a door makes the first read odd, then the reads differ)")
    lines = run(arm + [P(), "tick 1132", "pulsegen 7", "wake", "pulse", "plan", "pulsegen 6", "wake", "pulse"])
    check("a first read that is odd (a writer in the middle of a write): no post, nothing changed, Pulse due 32 ticks later"
          " (W 32); the next wake with the byte even posts",
          (per_wake(lines), ps(lines)[0][2:6], plans(lines)[0][:2], ps(lines)[1][2:4]), ([[], [55]], [0, 0, 1, 1164], [0, 32], [1, 55]))
    lines = run(arm + [P(), "tick 1132", "pulsetear", "wake", "pulse", "wake", "pulse", T(5)])
    check("two reads that differ (a whole write between them): no post, nothing changed, due 32 ticks later; then the post",
          (per_wake(lines), ps(lines)[0][1:6], ps(lines)[1][2:4], tel(lines, [42, 43])), ([[], [55]], [8, 0, 0, 1, 1164], [1, 55], [55, 1]))
    lines = run(arm + [P(), "tick 1132", "pulseposts 4294967295", "wake", T(6)])
    check("telemetry 43 wraps at 2^32 (u32)", tel(lines, [42, 43]), [55, 0])

    print("-- C4 F3: replace, count 0, a brightness change (v6-pulse-replace's subjects)")
    lines = run(arm + [P(), "tick 1132", "wake", "tick 1140", P(t0=100), "wake", "pulse", "tick 1272", "wake"])
    check("a PULSE that replaces a schedule mid-swell, its T0 ahead: the panel goes back to b (50) while T0 is ahead, then"
          " the new schedule's swell (T0 1240: 55 at 1272)",
          (per_wake(lines), ps(lines)[0][7]), ([[55], [50], [55]], 1240))
    lines = run(arm + [P(), "tick 1132", "wake", "tick 1150", P(t0=-80), "wake", "tick 1164", "wake", "tick 1196", "wake"])
    check("a PULSE that replaces one mid-swell with its T0 behind (1070) continues from the panel's level (E = 55): 60 at"
          " 1150 (its grid point 1134), nothing at 1164 (the same point), 57 at 1196",
          per_wake(lines), [[55], [60], [], [57]])
    lines = run(arm + [P(), "tick 1132", "wake", "msg " + pulse(count=0).hex(), "wake", "wake", "pulse", "plan"])
    check("count 0 mid-swell clears the schedule; the restore (b) posts at the next wake, once; no due time",
          (rcs(lines)[-1], per_wake(lines), ps(lines)[0][:5], plans(lines)[0][:2]), (0, [[55], [50], []], [0, 8, 0, 50, 0], [0, -1]))
    lines = run(arm + [P(), "tick 1132", "wake", "brightness 80", "tick 1164", "wake", "tick 1300", "wake"])
    check("a brightness change mid-swell is followed (b read at each wake): 80 + 80·20·4096/409600 = 96, then 80",
          per_wake(lines), [[55], [96], [80]])

    print("-- C4 F3: the release points (§8.6, §5.6; v6-pulse-release's subjects)")
    mid = arm + [P(), "tick 1132", "wake", "engos"]
    for label, ops in (("FB_RELEASE", ["settings " + FC_RELEASE.hex()]), ("mode 11", ["msg 0b"])):
        lines = run(mid + ops + ["engos", "pulse", "dmg", "wake", "wake", "pulse"])
        check(f"{label} ends the schedule (count 0) with the flags clear and gives the wake; that wake posts the restore once",
              (ps(lines)[0][0], dmg(lines)["flags"], engos(lines)[-1][2] > engos(lines)[0][2], per_wake(lines)[-2:], ps(lines)[1][2:4]),
              (0, 0, True, [[50], []], [0, 50]))
    # a lapse: the lease acquired at 1000 runs to 91,000; a schedule handled at 50,000 reaches past it (beat 80 at 90,960)
    lapse = arm + ["tick 50000", P(t0=0, count=81), "tick 90992", "wake", "engos", "tick 91100"]
    lines = run(lapse + ["msg " + pulse().hex(), "dmg", "engos", "pulse", "wake", "wake", "pulse"])
    check("a lapse noticed by a message (the PULSE it refuses, 3) ends the schedule and gives the wake; the restore once",
          (rcs(lines)[-1], refs(lines)[-1], engos(lines)[-1][2] > engos(lines)[0][2], ps(lines)[0][0], per_wake(lines)[-2:], ps(lines)[1][2:4]),
          (-1, (26, 3), True, 0, [[50], []], [0, 50]))
    lines = run(lapse + ["settings " + FC_ACQUIRE.hex(), "engos", "pulse", "dmg", "wake", "pulse"])
    check("a fresh acquire after a lapse nothing noticed ends the schedule (the flags clear); the restore once",
          (engos(lines)[-1][2] > engos(lines)[0][2], ps(lines)[0][0], dmg(lines)["flags"], per_wake(lines)[-1], ps(lines)[1][2:4]),
          (True, 0, 0, [50], [0, 50]))
    lines = run(mid + ["eng claim", "settings " + FC_RELEASE.hex(), "pulse", "engos", "eng letdown", "pulse", "engos", "wake"])
    check("a release point that finds the word held leaves the schedule to the holder's settlement, which clears it and"
          " gives the wake; that wake posts the restore", (ps(lines)[0][0], ps(lines)[1][0],
          engos(lines)[2][2] - engos(lines)[1][2], per_wake(lines)[-1]), (2, 0, 1, [50]))
    lines = run(mid + ["tick 1150", "settings " + FC_ACQUIRE.hex(), "msg " + kf, "pulse", "tick 1164", "wake"])
    check("a renewal and a page rebuild's live keyframe mid-schedule end nothing: it plays on (60 at 1164)",
          (ps(lines)[0][:2], per_wake(lines)[-1]), ([2, 6], [60]))

    print("-- C4 F3: refusals, flag bit 7 (v6-pulse-fail's subjects; §8.7)")
    def answers(setup, msgs):
        lines = run(setup + sum(([m, "dmg"] for m in msgs), []) + ["pulse"])
        return [(r, x) for r, x in zip(rcs(lines)[-len(msgs):], refs(lines)[-len(msgs):])], ps(lines)[-1][:2]
    got = answers(arm, ["msg " + pulse()[:15].hex(), "msg " + (pulse() + b"\x00").hex()])
    check("length short and long (1), nothing changed", got, ([(-1, (26, 1))] * 2, [0, 4]))
    for name, fl in (("ENGINE", FLAG_DRAW2 | FLAG_PULSE), ("PULSE", FLAG_DRAW2 | FLAG_ENGINE)):
        got = answers(arm[:3] + ["settings " + control(OP_FLAGS_SET, fl).hex(), "msg " + kf], [P()])
        check(f"{name} clear: 15", got, ([(-1, (26, 15))], [0, 4]))
    got = answers(arm[:3] + ["settings " + control(OP_FLAGS_SET, FLAG_ENGINE | FLAG_PULSE).hex(), "msg " + kf], [P()])
    check("DRAW2 clear: 9 (the prefix's)", got, ([(-1, (26, 9))], [0, 4]))
    S = 512 * 256
    # C4 F2: count 257 at the shortest period from t0 -65,536 ends inside the end bound (22,018 ticks), so only the count
    # check refuses it (the sweep found the old case, count 257 at the defaults, refused by the end bound as well)
    bad = [dict(count=257, period=87552, attack=1, decay=1, t0=-65536), dict(t0=-65537), dict(t0=65537, count=1), dict(period=87551), dict(period=1048577),
           dict(depth=0), dict(depth=26), dict(depth=-26), dict(decay=0), dict(attack=255, decay=258),
           dict(t0=209, count=176), dict(period=87552 + 255, attack=342 - 128 + 1)]
    good = [dict(count=256, period=87552, attack=1, decay=1, t0=-65536), dict(t0=-65536), dict(t0=65536, count=1),
            dict(period=87552, attack=64, decay=128), dict(period=1048576), dict(depth=25), dict(depth=-25), dict(depth=-1),
            dict(decay=1), dict(attack=255, decay=257), dict(t0=208, count=176), dict(period=87552 + 255, attack=342 - 128)]
    got = answers(arm, ["msg " + pulse(**kw).hex() for kw in bad])
    check("each value one past its limit (12): count 257, t0 -65,537 and 65,537, period 87,551 and 1,048,577, depth 0, 26,"
          " -26, decay 0, attack + decay past period / 256 (twice: once with period / 256 rounded down), the end bound at"
          " 90,001; nothing changed",
          got, ([(-1, (26, 12))] * len(bad), [0, 4]))
    got = answers(arm, ["msg " + pulse(**kw).hex() for kw in good])
    check("each value at its limit is taken: count 256, t0 -65,536 and 65,536, period 87,552 and 1,048,576, depth 25, -25,"
          " -1, decay 1, attack + decay = period / 256 (and with period / 256 rounded down), the end bound at 90,000",
          got[0], [(0, (0, 0))] * len(good))
    lines = run(arm + ["msg " + struct.pack("<BBiIHbBH", 26, 9, -70000, 5, 0, 0, 255, 0).hex(), "dmg", "pulse"])
    check("count 0 with every other field out of range is taken (the fields are not read)",
          (rcs(lines)[-1], ps(lines)[-1][:2]), (0, [0, 6]))
    lines = run(arm + ["tick 6000", P(count=300), "dmg"])
    check("a refusal is a 114 outcome 2 with its reason and no slot or tag (fields 1, 4, 10, 11)",
          msends(lines), [motion(1, 2, 6000, reason=12)])
    lines = run(arm + ["msg 1000", "msg " + (bytes([16, 1]) + pulse()).hex(), "dmg", "pulse"])
    check("sub 9 in a self-test step is refused (8)", (rcs(lines)[-1], refs(lines)[-1], ps(lines)[-1][:2]), (-1, (26, 8), [0, 4]))
    lines = run(["lens R", "tick 1000", "settings " + control(OP_FLAGS_SET, FLAG_PULSE).hex(), "dmg",
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PULSE).hex(), "dmg"])
    d = [dmg([l]) for l in lines if l.startswith("dmg ")]
    check("a FLAGS_SET of bit 7 without the lease: status 3; with it, alone, taken (status 0: ENGINE is checked where used)",
          [(x["status"], x["flags"]) for x in d], [(3, 0), (0, FLAG_PULSE)])
    lines = run(arm + [P(), "tick 1132", "wake", "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(),
                       "tick 1164", "wake", "tick 1300", "wake", "pulse"])
    check("a disarm mid-schedule (bit 7 cleared) ends nothing: it plays on to its end",
          (per_wake(lines), ps(lines)[-1][0]), ([[55], [60], [50]], 2))

    print("-- C4 F3X: an accepted top-level PULSE draws nothing, so it leaves the panel-stale mark as it was (D18)")
    hinted = "msg " + batch_hex(bytes([21]) + rect(0, 0, 8, 2) + bytes([3]), bytes([24, 0, 0, 1, 0]))
    def paths(lines): return [dmg([l])["lastPath"] for l in lines if l.startswith("dmg ")]
    lines = run(arm + [hinted, "dmg", hinted, "dmg", P(), hinted, "dmg", P(count=0), hinted, "dmg"])
    check("a PULSE (count 2, then count 0) between hinted batches: each next hinted present keeps its hint (rows, 1)",
          (rcs(lines)[-6:], paths(lines)[1:]), ([0, 0, 0, 0, 0, 0], [1, 1, 1]))
    lines = run(arm + [hinted, "dmg", hinted, "dmg", "msg " + batch_hex(pulse(), bytes([24, 0, 0, 1, 0])), "dmg", hinted, "dmg"])
    check("inside a batch the PULSE rides the batch's own present, which keeps the batch's hint, and the next hinted present"
          " keeps its own (the batch path presents; nothing marks)", (rcs(lines)[-3:], paths(lines)[1:]), ([0, 0, 0], [1, 1, 1]))
    lines = run(arm + [hinted, "dmg", hinted, "dmg", P(depth=0), hinted, "dmg", hinted, "dmg"])
    check("a refused PULSE (12) is a gated message that ended without presenting: the panel is marked stale as for every"
          " other refused mode-26 message, so the next hinted present goes whole (0) and the one after keeps its hint",
          (rcs(lines)[-3:], paths(lines)[1:]), ([-1, 0, 0], [1, 0, 1]))
    lines = run(arm + [hinted, "dmg", hinted, "dmg",
                       "msg " + batch_hex(bytes([21]) + rect(0, 100, 8, 2) + bytes([3]), pulse(), pulse(depth=0)), "dmg",
                       hinted, "dmg", hinted, "dmg"])
    check("a batch refused part-way after an accepted PULSE (a fill, the PULSE, a PULSE refused 12) has changed the shadow"
          " without a present: it marks the panel stale (the PULSE's note is top-level only), so the next hinted present"
          " goes whole", (rcs(lines)[-3:], refs(lines)[-3], paths(lines)[1:]), ([-1, 0, 0], (26, 12), [1, 1, 0, 1]))

def inst_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 v2 record of level 15 at off4 4
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    draw2 = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "msg " + kf]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, REC), m19(16, P1)]
    def refs_of(setup, msgs):
        """(rc, the refusal's mode byte, its reason, the busy word) after each message of `msgs`."""
        cmds = list(setup)
        for m in msgs: cmds += [m, "dmg", "eng"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        w = [int(l.split()[1]) for l in lines if l.startswith("eng ") and not l.startswith("eng claim")]
        return [(r, x["refMode"], x["refReason"], e) for r, x, e in zip(rcs(lines)[-len(msgs):], d, w)]
    def msends(lines): return [l for l in sends(lines) if l.split()[3][8:12] == "9207"]   # field 114's tag
    def insts(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("inst ")]
    def shadow_crcs(lines): return [l.split()[1] for l in lines if l.startswith("crc ")]

    print("-- C1 instruments: no shadow (4) in every shadow mode, reached through `shadow 0`")
    # zlib_glue.c 588 (modes 13/14/15, before their length), 649 (mode 9), 682 (mode 6), 740 (mode 3); damage_draw.c 752
    # (modes 17/18/21/22/23, before their length, as mode 26's A.6). texture_cache.c's own checks in 13/14/15 are the
    # same guard's twins: their only caller passes the shadow 588 tested
    v1 = [bytes([3, 0, 0, 1, 1, 7, 0, 0x78]),                          # a 4x2 box at (0, 0), fid 7, one stream byte
          bytes.fromhex(kf),                                           # the keyframe
          bytes([9]) + rect(0, 0, 8, 8) + rect(16, 16, 8, 8),          # an 8x8 copy
          bytes([13]) + bytes(7), bytes([14]) + bytes(7) + bytes([1]) + b"A", bytes([15]) + bytes(5) + bytes([0])]
    v2 = [bytes([m]) for m in (17, 18, 21, 22, 23)]                    # the mode byte alone: no shadow comes first
    got = refs_of(draw2 + ["shadow 0"], ["msg " + m.hex() for m in v1 + v2])
    check("with no display allocation every shadow mode is refused (4): modes 3, 6, 9 after their own structure, modes 13,"
          " 14, 15 and the v2 ops 17, 18, 21, 22, 23 first", [g[:3] for g in got],
          [(-1, m[0], 4) for m in v1] + [(-1, m[0], 4) for m in v2])
    lines = run(draw2 + ["msg " + (bytes([15]) + bytes(5) + bytes([0])).hex(), "dmg"])
    check("mode 15 with no stock font loaded (the host has none: the font root word reads 0) is refused (5), not drawn"
          " (texture_cache.c 485)", (rcs(lines)[-1], dmg(lines)["refMode"], dmg(lines)["refReason"]), (-1, 15, 5))

    print("-- C1 instruments: §5.5's order where two neighbours can both fail")
    check("no flags at all: DRAW2 (9) before ENGINE (15)", refs_of(lease, [play(0)]), [(-1, 26, 9, 0)])
    check("no lease and the word held: the lease (3) before the claim (14); the holder's word stands",
          refs_of(["lens R", "tick 1000", "eng claim"], [play(0)]), [(-1, 26, 3, 1)])
    check("the word held and no flags: the claim (14) before DRAW2 (9)",
          refs_of(lease + ["eng claim"], [play(0)]), [(-1, 26, 14, 1)])
    TWO = prog(track([seg(FILL, 2, kind=5), seg(FILL, 2, kind=6)], 2, (10, 10, 20, 8)))   # two moving segments
    lines = run(arm + [m19(16, TWO), play(0), close(0), retarget(0), "dmg"])
    check("a RETARGET of a slot a CLOSE emptied, whose program had two moving segments: the empty slot (16) before the"
          " shape (12)", (rcs(lines)[-3:], dmg(lines)["refMode"], dmg(lines)["refReason"]), ([0, 0, -1], 26, 16))

    print("-- C1 instruments: a live keyframe that cannot claim the word (damage_motion.c 373)")
    lines = run(arm + [play(0), "crc", "eng claim", "msg " + kf, "dmg", "crc", "inst 0", "eng letdown", "msg " + kf, "inst 0"])
    check("is refused (14) whole: nothing inflated, the instance still drawing, no notify; after the let-down it closes it"
          " (one outcome-1 body)", (rcs(lines)[-3:], (dmg(lines)["refMode"], dmg(lines)["refReason"]),
                                    len(set(shadow_crcs(lines))), [i[0] for i in insts(lines)], len(msends(lines))),
          ([0, -1, 0], (6, 14), 1, [1, 0], 1))

    print("-- C1 instruments: a mode 26 dropped for a still-pending frame (14) sends its outcome-2 body (zlib_glue.c image_worker)")
    lines = run(arm + ["hold 1", "msg " + kf, close(0), "dmg", "hold 0"])
    check("the CLOSE is dropped (14) and its body names the slot and the reason", (rcs(lines)[-1], msends(lines)),
          (-1, [motion(1, 2, 1000, slot=0, reason=14)]))

    print("-- C1 instruments: peek never writes the survival record (A.18): only a get moves it")
    G = 1000
    base = ["lens R", f"tick {G}", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
            m19(128, bytes(4))]
    gens = []
    for mid in ("refresh", "settings " + control(OP_TELEMETRY, 3).hex()):
        lines = run(base + [f"tick {G + (1 << 30)}", mid, f"tick {G + (1 << 31) + 100}", "dmg"])
        gens.append(dmg(lines)["gen"])
    check("2^31 + 100 ticks after the last get the context reads as stale although a stock refresh (peek, on the display"
          " task) ran halfway; a get halfway keeps it live (field 17 still 1)", gens, [0, 1])

    print("-- C1 instruments: an allocation that fails (`allocfail`, heap 13 exhausted) is refused (11) and leaves nothing")
    zl = b"".join(o.to_bytes(2, "little") + len(d).to_bytes(2, "little") + d for o, d in ((4, bytes(range(100))),))
    zw = "msg " + (bytes([25]) + zlib.compress(zl)).hex()
    z_arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex()]
    m12 = "msg " + (bytes([12]) + (512).to_bytes(2, "little") + (4).to_bytes(2, "little") + bytes(4)).hex()
    cases = [(lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "allocfail 1"], m19(16, REC)),  # damage_draw.c 445
             (lease + ["allocfail 1"], m12),                                                                    # texture_cache.c 249
             (draw2 + ["allocfail 1"], "msg " + (bytes([23, 0, 0]) + rect(0, 0, 100, 40)).hex()),             # damage_draw.c 703
             (lease + ["allocfail 1"], "msg 1000"),                                                             # damage_ext.c 639
             (z_arm + ["allocfail 1"], zw), (z_arm + ["allocfail 2"], zw), (z_arm + ["allocfail 3"], zw)]       # 25: out, state, cache
    got = []
    for setup, msg in cases:
        lines = run(setup + [msg, "dmg", "flags", msg, "dmg"])
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        fl = [l for l in lines if l.startswith("flags ")][-1].split()
        got.append((rcs(lines)[-2:], d[0]["refMode"], d[0]["refReason"], d[0]["cache"], int(fl[5])))
    check("mode 19's cache, mode 12's cache, a mode-23 slot, the self-test's scratch, and mode 25's output, inflate state"
          " and cache: each refused (11) with nothing allocated and the allocation bit set (field 11 bit 4); sent"
          " again with the heap back, each lands",
          got, [([-1, 0], 19, 11, 0, 1), ([-1, 0], 12, 11, 0, 1), ([-1, 0], 23, 11, 0, 1), ([-1, 0], 16, 11, 0, 1),
                ([-1, 0], 25, 11, 0, 1), ([-1, 0], 25, 11, 0, 1), ([-1, 0], 25, 11, 0, 1)])

    print("-- C1 instruments: the record walk keeps its reads inside the cache (damage_motion.c 475, 506; `cachetail`)")
    # the cache is 64 KiB (no op 5); what lies past its end is planted with `cachetail`, so that with the bound guard
    # removed the walk would find a well-formed rest of the program there and accept it
    tr = track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8))             # 44 B: a track header and one segment
    over = bytes([1, 1]) + (4 + len(tr)).to_bytes(2, "little")         # a header in the cache's last 4 bytes, length 48
    lines = run(arm + [m19(16383, over), "cachetail 0 " + tr.hex(), play(0, prog4=16383), "dmg"])
    check("a program whose length runs past the cache's end is refused (5), whatever lies past the end",
          (rcs(lines)[-1], dmg(lines)["refMode"], dmg(lines)["refReason"]), (-1, 26, 5))
    PT = prog(track([seg(FILL, 3, ease=2, kind=5, table=16384)], 2, (10, 10, 20, 8)))   # its table at byte 65,536: the end
    lines = run(arm + [m19(512, PT), "cachetail 0 " + table(1365, 2730, 4096).hex(), play(0, prog4=512), "dmg"])
    check("a segment whose ease table starts at the cache's end is refused (5), whatever lies past the end",
          (rcs(lines)[-1], dmg(lines)["refMode"], dmg(lines)["refReason"]), (-1, 26, 5))

# ---- C2 (FIRMWARE.md §6): mode 27, the input hook, COMMIT · DISCARD · SETTLE, HOLD, notify 115 — each from the
# contract's text; the build spec's F1 pins (C2-spec.md §3, F1) ----
def bset(entry, dev, eid, lst, step, slot, period=34, prog4=16, params=((0, 0),) * 4):
    # [27][0] entry · devType · eventId · list · step s8 · slot · period · prog u16 · 4 × {kind u8, arg s16} (§6.3)
    return (bytes([27, 0, entry, dev, eid, lst, step & 0xFF, slot, period]) + struct.pack("<H", prog4)
            + b"".join(struct.pack("<Bh", k, a) for k, a in params))
def bclear(entry): return bytes([27, 1, entry])
def blst(lst, items=0xFFFF, count=8, shift=0, pitch=32, mark=1):
    return bytes([27, 2, lst]) + struct.pack("<HHhhB", items, count, shift, pitch, mark)
def M(b): return "msg " + b.hex()
ANY, RING = 0xFF, 4
def blists(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("blist ")]
def bentries(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("bentry ")]
def binds(lines): return [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("bind ")]
def gates(lines): return [tuple(int(v) for v in l.split()[6].split("/")) + (int(l.split()[4]),) for l in lines if l.startswith("crc ")]

def bind_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 v2 record of level 15 at off4 4
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND).hex(), "msg " + kf,
                   m19(4, REC), m19(16, P1)]
    def refs_of(setup, msgs):
        """(rc, the refusal's mode byte, its reason, the busy word) after each of `msgs`."""
        cmds = list(setup)
        for m in msgs: cmds += [m, "dmg", "eng"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        w = [int(l.split()[1]) for l in lines if l.startswith("eng ") and not l.startswith("eng claim")]
        return [(r, x["refMode"], x["refReason"], e) for r, x, e in zip(rcs(lines)[-len(msgs):], d, w)]

    print("-- C2: mode 27's check order (§6.3): each message fails the named check and a later one")
    flags = lambda f: "settings " + control(OP_FLAGS_SET, f).hex()
    got = refs_of(lease + ["settings " + FC_RELEASE.hex()], [M(bset(0, ANY, 4, 0, 1, 0)[:-1])])        # length, no lease
    got += refs_of(["lens R", "tick 1000", "eng claim"], [M(bset(0, ANY, 4, 0, 1, 0))])                # no lease, word held
    got += refs_of(lease + ["eng claim"], [M(bset(0, ANY, 4, 0, 1, 0))])                               # word held, no DRAW2
    got += refs_of(lease + [flags(FLAG_BIND)], [M(bset(0, ANY, 4, 0, 1, 0))])                          # BIND alone: no DRAW2 first
    got += refs_of(lease + [flags(FLAG_DRAW2 | FLAG_BIND)], [M(bset(9, ANY, 4, 0, 1, 0))])             # no ENGINE, a bad entry
    got += refs_of(lease + [flags(FLAG_DRAW2 | FLAG_ENGINE)], [M(bset(9, ANY, 4, 0, 1, 0))])           # no BIND, a bad entry
    got += refs_of(arm, [M(bset(0, ANY, 4, 0, 1, 0, period=15, prog4=0x100)),                          # 12 before 5
                         M(blst(0, items=0x3000, count=0)), M(blst(0, items=0x3FFF, count=8)),        # 12 before 5; then 5
                         M(bset(0, ANY, 4, 0, 1, 0, prog4=0x100)),                                     # no program there: 5
                         M(bytes([27, 3, 0])), M(bytes([27, 3])), M(bytes([27]))])                     # unknown sub: 12; 1; 1
    check("mode 27's order: length (1) -> the lease (3) -> the word (14) -> DRAW2 (9; BIND alone is 9) -> ENGINE (15; DRAW2"
          " and BIND without it) -> BIND (15) -> values (12) -> LIST's item table (5) / SET's program (5); an unknown sub of"
          " 3 bytes is 12, any other length 1; every refusal leaves the word IDLE", got,
          [(-1, 27, 1, 0), (-1, 27, 3, 1), (-1, 27, 14, 1), (-1, 27, 9, 0), (-1, 27, 15, 0), (-1, 27, 15, 0), (-1, 27, 12, 0), (-1, 27, 12, 0),
           (-1, 27, 5, 0), (-1, 27, 5, 0), (-1, 27, 12, 0), (-1, 27, 1, 0), (-1, 27, 1, 0)])
    lines = run(arm + [M(bset(0, ANY, 4, 0, 1, 0, prog4=0x100)), "dmg"])
    n = len(sends(lines))
    lines = run(arm + [M(bset(0, ANY, 4, 0, 1, 0, prog4=0x100)), "dmg", "settings " + control(OP_TELEMETRY, 5).hex()])
    check("a refusal of mode 27 sends no notify (the arming's own replies only); the record holds it (23-25)",
          (len(sends(lines)) - n, sends(lines)[-1].split()[3][8:12], dmg(lines)["refMode"], dmg(lines)["refReason"]),
          (1, "fa06", 27, 5))

    print("-- C2: SET's two shapes, report-only, one slot per list (§6.3)")
    bad = [bset(0, ANY, i, 0, 1, 0) for i in (1, 3, 0xD, 0xE)] + [bset(0, 0, 4, 0, 1, 0), bset(0, ANY, 5, 0, 0, 0),
           bset(0, 0, 0, 0, 0, 0), bset(0, RING, 0, 0, 1, 0), bset(0, RING, 0, 0, 0, 0, period=15, prog4=0xFFFF),
           bset(0, RING, 0, 0, 0, 0, prog4=0xFFFF, params=((3, 0), (0, 0), (0, 0), (0, 0)))]
    got = refs_of(arm, [M(b) for b in bad] + [M(bset(0, ANY, 4, 0, 1, 0, prog4=0xFFFF))])
    check("ids 1, 3, 0xD, 0xE; ids 4/5 with devType not 0xFF or step 0; id 0 with devType not 4 or step not 0; a report-only"
          " SET with period 15 or a kind 3 — each refused 12; a scroll entry naming 0xFFFF refused 5",
          [g[2] for g in got], [12] * 10 + [5])
    lines = run(arm + [M(bset(0, RING, 0, 0, 0, 0, prog4=0xFFFF)), M(bset(1, ANY, 4, 0, 1, 0)), M(bset(2, ANY, 5, 0, -1, 0)),
                       M(bset(3, ANY, 4, 1, 1, 1)), M(bset(4, ANY, 5, 0, -1, 1)), M(bset(5, RING, 0, 1, 0, 0, prog4=0xFFFF)),
                       M(bset(1, ANY, 4, 0, 1, 2)), "bentry 0", "bentry 1", "bind", "dmg"])
    check("a report-only tap entry (prog 0xFFFF) is taken; one slot per list: a second entry binding list 0 to slot 1 and a"
          " tap entry binding list 1 to slot 0 are refused 12, and so is re-binding entry 1 to slot 2 while entry 2 holds"
          " list 0 at slot 0", (rcs(lines)[-7:], bentries(lines)[0][:8], bentries(lines)[1][5], binds(lines)[0][4]),
          ([0, 0, 0, 0, -1, -1, -1], [1, RING, 0, 0, 0, 0, 34, 0xFFFF], 0, 0b110001))

    print("-- C2: the empty table, LIST, CLEAR (§6.3)")
    lines = run(arm + [M(bset(0, ANY, 4, 0, 1, 0)), M(blst(0, count=8, shift=3, mark=7)), "blist 0", "bind",
                       M(blst(0, count=8, shift=4, mark=8)), "blist 0", M(blst(0, count=8, shift=1, mark=9)), "blist 0",
                       M(blst(0, count=8, shift=-9, mark=9)), "blist 0", M(blst(0, count=4, shift=0, mark=10)), "blist 0",
                       M(blst(1, count=5, shift=2, pitch=-3, mark=2)), "blist 1",
                       M(bclear(0)), "bentry 0", "bind", "blist 0"])
    L = blists(lines)
    check("LIST: a new list from 0 (0 + 3), its mark; a shift inside the count (3 + 4 = 7); past the end lost (0xFFFF); a"
          " lost cursor stays lost under any shift and count; another list from 0 with its pitch; CLEAR of an entry leaves"
          " the lists; the table stays live", ([l[2] for l in L], [l[4] for l in L], L[5][3], bentries(lines)[0][0],
                                                binds(lines)[-1][0], L[6][:3]),
          ([3, 7, 0xFFFF, 0xFFFF, 0xFFFF, 2, 0xFFFF], [7, 8, 9, 9, 10, 2, 10], 0xFFFD, 0, 1, [0xFFFF, 4, 0xFFFF]))
    lines = run(arm + [M(bset(0, ANY, 4, 0, 1, 0)), M(bset(1, ANY, 5, 0, -1, 0)), M(bclear(0xFF)), "bentry 0", "bentry 1", "bind",
                       M(bclear(8)), "dmg"])
    check("CLEAR 0xFF removes every entry, the table stays live with none (field 39 reads 0); an entry past 7 is refused 12",
          ([x[0] for x in bentries(lines)], binds(lines)[0][:1] + binds(lines)[0][4:5], dmg(lines)["refReason"]),
          ([0, 0], [1, 0], 12))

    print("-- C2: where mode 27 runs (§6.3): not gated, nothing presented; in a batch; refused 8 in a step")
    fill = bytes([21, 0, 0, 0, 0, 8, 0, 8, 0, 5])
    lines = run(arm + ["crc", M(bset(0, ANY, 4, 0, 1, 0)), "crc", "msg " + batch_hex(fill, bset(1, ANY, 5, 0, -1, 0)), "crc",
                       "msg 1000", "msg " + (bytes([16, 1]) + bset(2, ANY, 4, 0, 1, 0)).hex(), "dmg",
                       "msg " + (bytes([16, 1]) + bytes.fromhex(batch_hex(fill, bset(2, ANY, 4, 0, 1, 0)))).hex(), "dmg",
                       "msg 1002", "bentry 1", "bentry 2"])
    g = gates(lines)
    refs = [(x["refMode"], x["refReason"]) for x in (dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg "))]
    check("alone it takes no display gate and presents nothing; in a batch after a fill it is applied and the batch presents"
          " once; in a self-test step it is refused 8, at the step's top level (its own byte) and in a batch the step"
          " carries (its own byte too: the step's list reads the sub-message, §5.5's rule for 26), and writes nothing",
          (g[1][0] - g[0][0], g[1][2] - g[0][2], g[2][0] - g[1][0], g[2][2] - g[1][2], rcs(lines)[-6:], refs,
           bentries(lines)[0][0], bentries(lines)[1][0]),
          (0, 0, 1, 1, [0, 0, 0, -1, -1, 0], [(27, 8), (27, 8)], 1, 0))
    # C2 F2's fix round (the first review pass, F6): an unknown sub is 3 bytes, so without its guard the SET checks would
    # read the 20 bytes after it — here a batch's trailing bytes laid out as a valid scroll entry's tail
    tail = bytes([ANY, 4, 0, 1, 0, 34]) + struct.pack("<H", 16) + b"".join(struct.pack("<Bh", 0, 0) for _ in range(4))
    unk = bytes([27, 3, 0])
    lines = run(arm + ["msg " + (bytes([8, 1]) + len(unk).to_bytes(2, "little") + unk + tail).hex(), "dmg", "bentry 0", "bind"])
    check("C2 F2 fix round: mode 27's unknown sub (3 B) followed by bytes that would complete a valid SET: refused 12 by its"
          " own guard, no entry written, the table not live",
          (rcs(lines)[-1], (dmg(lines)["refMode"], dmg(lines)["refReason"]), bentries(lines)[0][0], binds(lines)[0][0]),
          (-1, (27, 12), 0, 0))


def applied(S, dev, eid, uptime, entry=0, outcome=0, reason=0, lst=0, cursor=0, slot=0, P=None, prog=16, us=0, mark=1,
            short=False, timed=True):
    """A notify-115 package (FIRMWARE.md §6.5): refused 3 or 14 carry 1, 2, 3, 5, 6, 15 only; every other report 1-9 and
    15-17, with 10-14 when P is given (outcome drew, or reason 17, of an entry with a program)."""
    b = field(1, S) + field(2, dev) + field(3, eid)
    if short:
        b += field(5, 2) + field(6, reason) + field(15, uptime)
    else:
        b += field(4, entry) + field(5, outcome) + field(6, reason) + field(7, lst) + field(8, cursor) + field(9, slot)
        if P is not None: b += b"".join(field(10 + i, v & 0xFFFF) for i, v in enumerate(P)) + field(14, prog)
        b += field(15, uptime) + (field(16, us) if timed else b"") + field(17, mark)   # 16 omitted untimed (F2 fix round)
    return f"send 1 9 {(bytes([0x08, 3, 0x10, 0]) + ldelim(115, b)).hex()}"
def asends(lines): return [l for l in lines if l.split()[0] in ("send", "unsent") and l.split()[3][8:12] in ("9207", "9a07")]
def kcounts(lines): return [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("kcount ")]
def sendwords(lines): return [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("sendword ")]
def locs(lines): return [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("loc ")]
def inputs(lines): return [int(l.split()[1]) for l in lines if l.startswith("input ")]
def words(lines): return [int(l.split()[1]) for l in lines if l.startswith("eng ") and not l.startswith("eng claim")]
UP, DOWN, TAP = 4, 5, 0

def fire_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 v2 record of level 15 at off4 4
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),     # T 8: a level-5 fill and the record moved 12 -> 16
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    P2 = prog(track([seg(FILL, 3, kind=9)], 2, (100, 100, 20, 8)))   # T 3, elsewhere on the panel, at off4 64
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(4, REC), m19(16, P1), m19(64, P2)]
    bound = arm + [M(bset(0, ANY, UP, 0, 1, 0)), M(bset(1, ANY, DOWN, 0, -1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    inp = lambda dev, eid: f"input {dev} {eid} 0"

    print("-- C2: the hook's pass-through and page test (§6.2 steps 1-3)")
    lines = run(lease + ["kcount", inp(RING, UP), "kcount", "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf,
                         inp(RING, UP), "kcount", "page 0"] + bound[len(lease):] + [inp(RING, UP), "kcount", "page 1", "bind",
                         "sendword"])
    check("unarmed, armed with no live table, and bound with a stock page in front: each gesture goes to the stock dispatcher"
          " once with the unchanged record, its result returned, no S taken and no report sent",
          (inputs(lines), kcounts(lines)[1:], binds(lines)[0][1:3], len(asends(lines))),
          ([0x2A] * 3, [[1, 0, 0]] * 3, [0, 0], 0))
    lines = run(["lens R", "ctxslot 0", inp(RING, UP), "ctxany", "kcount", "ctxslot 1"])
    check("with no context the hook makes none (peek, never get) and hands the gesture on",
          ([l for l in lines if l.startswith("ctxany")], kcounts(lines)), (["ctxany 0"], [[1, 0, 0]]))

    print("-- C2: a scroll fire (§6.2, §6.4, §6.5)")
    lines = run(bound + ["crc", "tick 2000", inp(RING, UP), "kcount", "crc", "loc 0", "blist 0", "bind", "eng", "sendword",
                         "tick 2001", "wake", "ppx 10 10 20 8", "px 10 10 20 8"])
    ref = run(arm + ["tick 2000", play(0, prog4=16, P=(0, 0, 0, 0)), "ppx 10 10 20 8"])
    shadow0 = run(arm + ["px 10 10 20 8"])
    crcs = [l.split()[1] for l in lines if l.startswith("crc ")]
    check("a bound scroll on the EvenHub page: S 1, the report (outcome 0 drew, entry 0, list 0, the cursor after it 1, slot 0,"
          " P0..P3 and prog, uptime, µs 0 on the host, mark 1) sent with the word down, then one stock call",
          (asends(lines), kcounts(lines), sendwords(lines)[-1][1], words(lines)),
          ([applied(1, RING, UP, 2000, cursor=1, P=(0, 0, 0, 0))], [[1, 0, 0]], 0, [0]))
    check("the fire opens a local instance in the bound slot (drawing, local, d 0, T 8, tag S) and leaves the shadow; the"
          " list's cursor 1 and newest S 1; field 35 and 36 read 1",
          (crcs[0] == crcs[1], locs(lines)[0], blists(lines)[0][2], blists(lines)[0][5:], binds(lines)[0][1:3]),
          (True, [1, 1, 0, 8, 1], 1, [1, 1], [1, 1]))
    check("the engine's next wake draws step 1 on the panel — the picture a phone PLAY of the same program shows at step 1 —"
          " and the shadow still holds the frame before the gesture",
          ([l.split()[1] for l in lines if l.startswith("ppx")], [l.split()[1] for l in lines if l.startswith("px ")]),
          ([l.split()[1] for l in ref if l.startswith("ppx")], [l.split()[1] for l in shadow0 if l.startswith("px ")]))
    lines = run(bound + [M(bset(2, ANY, UP, 1, 2, 1)), M(blst(1, count=8, shift=0, mark=3)), M(bset(0, ANY, DOWN, 0, -1, 0)),
                         "tick 2000", inp(0, UP), inp(1, DOWN)])
    check("ids 4 and 5 from any source (temple slides, devType 0 and 1): the lowest-numbered matching entry fires — entry 2 for"
          " id 4 once entry 0 was re-bound to id 5 (whose step -1 from cursor 0 is the staged edge)",
          [l.split()[3] for l in asends(lines)],
          [applied(1, 0, UP, 2000, entry=2, lst=1, cursor=2, slot=1, P=(0, 0, 0, 0), mark=3).split()[3],
           applied(2, 1, DOWN, 2000, entry=0, cursor=0, P=None, outcome=1, mark=1).split()[3]])

    print("-- C2: the fire's refusals, each carrying S (§6.2 steps 5-10, §6.5's bodies)")
    lines = run(bound + ["tick 200000", inp(RING, UP), "bind", "eng"])
    check("the lease lapsed at the fire: refused 3, the short body (1, 2, 3, 5, 6, 15) carrying S (field 35 counts it)",
          (asends(lines), binds(lines)[0][2], words(lines)), ([applied(1, RING, UP, 200000, reason=3, short=True)], 1, [0]))
    lines = run(bound + ["tick 2000", "eng claim", inp(RING, UP), "eng", "eng letdown", "eng", "kcount"])
    check("the word held (by another holder): refused 14, the short body carrying S, the word left as that holder had it; the"
          " gesture still goes on (one stock call, made while the other holder still holds the word)",
          (asends(lines), words(lines), kcounts(lines)[-1]), ([applied(1, RING, UP, 2000, reason=14, short=True)], [1, 0], [1, 1, 0]))
    lines = run(bound + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_BIND).hex(), "tick 2000", inp(RING, UP), "eng",
                         "loc 0"])
    check("BIND without ENGINE: the hint matches, the read under the word refuses 15 (the full body, no 10-14), nothing opens",
          (asends(lines), words(lines), locs(lines)[0][0]), ([applied(1, RING, UP, 2000, reason=15, outcome=2)], [0], 0))
    lines = run(bound + [M(blst(0, count=8, shift=9, mark=2)), "tick 2000", inp(RING, UP), "eng"])
    check("a lost cursor: refused 18, field 8 0xFFFF, nothing drawn",
          (asends(lines), words(lines)), ([applied(1, RING, UP, 2000, reason=18, outcome=2, cursor=0xFFFF, mark=2)], [0]))
    lines = run(bound + [M(blst(0, count=8, shift=7, mark=2)), "tick 2000", inp(RING, UP), "loc 0", "blist 0",
                         M(bset(0, ANY, UP, 3, 1, 3, params=((0, 0), (2, 40), (0, 0), (0, 0)))), M(blst(3, count=8, pitch=32767, mark=5)),
                         inp(RING, UP), "eng"])
    check("the staged edge (cursor 7 of 8, step +1): outcome 1, the cursor kept, nothing opened; a kind-2 parameter outside s16"
          " (1 × 32767 + 40): refused 12, no 10-14",
          (asends(lines)[0].split()[3], locs(lines)[0][0], blists(lines)[0][2], [l.split()[3] for l in asends(lines)[1:]], words(lines)),
          (applied(1, RING, UP, 2000, outcome=1, cursor=7, mark=2).split()[3], 0, 7,
           [applied(2, RING, UP, 2000, entry=0, lst=3, slot=3, outcome=2, reason=12, mark=5).split()[3]], [0]))
    items = struct.pack("<8h", 16, 17, 18, 19, 20, 21, 22, -23)        # an item table of 8 off4 entries at off4 200
    K1 = lambda arg: M(bset(0, ANY, UP, 0, 1, 0, params=((0, 7), (1, arg), (2, -5), (0, 0))))
    lines = run(bound + [m19(200, items), K1(0), M(blst(0, count=8, mark=6)), "tick 2000", inp(RING, UP),
                         M(blst(0, items=200, count=8, mark=7)), K1(7), inp(RING, UP), K1(-2), inp(RING, UP), "loc 0",
                         K1(0), inp(RING, UP)])
    check("kind 1 with no item table: the edge; c' + arg past the list (1 + 7) or before it (1 - 2): the edge, nothing opened;"
          " inside it, the table's entry (P1 = item[1] = 17) beside kind 0's arg (7) and kind 2's c' × pitch + arg (32 - 5)",
          ([l.split()[3] for l in asends(lines)], locs(lines)[0][0]),
          ([applied(1, RING, UP, 2000, outcome=1, cursor=0, mark=6).split()[3],
            applied(2, RING, UP, 2000, outcome=1, cursor=0, mark=7).split()[3],
            applied(3, RING, UP, 2000, outcome=1, cursor=0, mark=7).split()[3],
            applied(4, RING, UP, 2000, cursor=1, mark=7, P=(7, 17, 1 * 32 - 5, 0)).split()[3]], 0))
    bad = bytes([2]) + P1[1:]                                          # the program rewritten: version 2
    lines = run(bound + [m19(16, bad), "tick 2000", inp(RING, UP), "eng", "loc 0"])
    check("a program rewritten after its SET: the walk at the fire refuses 5, nothing opens",
          (asends(lines), words(lines), locs(lines)[0][0]), ([applied(1, RING, UP, 2000, reason=5, outcome=2)], [0], 0))
    # C2 F2: three of F1's guards the mutation sweep found pinned by nothing (each watched by the sweep, C2-F2-built.md)
    selfp = prog(track([seg(FILL, 4, kind=5)], SELF, (10, 10, 20, 8)))     # a well-formed program with a `self` backdrop
    lines = run(bound + [m19(16, selfp), "tick 2000", inp(RING, UP), "eng", "loc 0"])
    check("C2 F2: a program rewritten after its SET into one with a `self` backdrop: the fire refuses 5 (a local draw captures"
          " nothing), nothing opens", (asends(lines), words(lines), locs(lines)[0][0]),
          ([applied(1, RING, UP, 2000, reason=5, outcome=2)], [0], 0))
    lines = run(bound + ["engnull 1", "tick 2000", inp(RING, UP), "eng", "loc 0"])
    check("C2 F2: the thread's flags not made at the fire's first use: refused 11, nothing opens",
          (asends(lines), words(lines), locs(lines)[0][0]), ([applied(1, RING, UP, 2000, reason=11, outcome=2)], [0], 0))
    lines = run(arm + [M(bset(0, ANY, UP, 0, 1, 4)), "dmg", M(bset(0, ANY, UP, 0, 1, 3)), "dmg"])
    d = [dmg([l]) for l in lines if l.startswith("dmg ")]
    check("C2 F2: a SET naming slot 4 is refused 12 (slots 0..3; a fire would index past the instance table); slot 3 taken",
          (rcs(lines)[-2:], d[0]["refMode"], d[0]["refReason"]), ([-1, 0], 27, 12))

    print("-- C2: the close set and the sends' order (§6.2 steps 11, 15)")
    lines = run(bound + ["tick 2000", play(1, prog4=16, tag=0x77), "tick 2010", inp(RING, UP), "loc 1", "loc 0"])
    a = asends(lines)
    check("a fire whose areas meet a drawing phone instance in another slot closes it: its outcome-1 114 is sent before the"
          " fire's 115", ([l.split()[3][8:12] for l in a], locs(lines)[0][0], locs(lines)[1][:2]),
          (["9207", "9a07"], 0, [1, 1]))
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2010", inp(RING, UP), "loc 0", "blist 0"])
    check("a second fire in its own slot closes the first local instance silently (no 114) and opens its own (tag 2, cursor 2)",
          ([l.split()[3][8:12] for l in asends(lines)], locs(lines)[0], blists(lines)[0][2]), (["9a07", "9a07"], [1, 1, 0, 8, 2], 2))
    lines = run(bound + ["sendfail 1", "tick 2000", inp(RING, UP), "sendfail 0", "bind", "settings " + control(OP_TELEMETRY, 3).hex()])
    check("a report whose send fails: field 38 + 1, sent once and not again (one attempt)",
          ([l.split()[0] for l in lines if l.split()[0] in ("send", "unsent") and "9a07" in l], binds(lines)[0][3]), (["unsent"], 1))

    print("-- C2: taps (§6.2, §6.4 the tap press, the report-only entry)")
    PRESS = bset(4, RING, TAP, 0, 0, 0, period=34, prog4=64)
    lines = run(bound + [M(PRESS), "tick 2000", inp(RING, TAP), "loc 0", "blist 0", inp(0, TAP), "kcount"])
    check("a ring tap presses: outcome 0 drew with its program's P and prog, the cursor unmoved, newest S its S; a temple tap"
          " (devType 0) passes through with no report",
          (asends(lines), locs(lines)[0][:2], blists(lines)[0][2], blists(lines)[0][5:], kcounts(lines)),
          ([applied(1, RING, TAP, 2000, entry=4, P=(0, 0, 0, 0), prog=64)], [1, 1], 0, [1, 1], [[2, 0, 0]]))
    lines = run(bound + [M(PRESS), "tick 2000", inp(RING, UP), "tick 2010", inp(RING, TAP), "loc 0", "blist 0"])
    check("a tap whose close set holds a local instance (an uncommitted scroll in its slot): refused 17 with its P and prog,"
          " nothing closed",
          ([l.split()[3] for l in asends(lines)][1:], locs(lines)[0][:2] + locs(lines)[0][4:], blists(lines)[0][2]),
          ([applied(2, RING, TAP, 2010, entry=4, outcome=2, reason=17, cursor=1, P=(0, 0, 0, 0), prog=64).split()[3]], [1, 1, 1], 1))
    RO = bset(4, RING, TAP, 0, 0, 0, prog4=0xFFFF)
    lines = run(bound + [M(RO), "tick 2000", inp(RING, TAP), "loc 0", "blist 0", "bind", "crc"])
    check("the report-only entry: outcome 0 with no 10-14, nothing opened, the cursor and newest S untouched (S still taken)",
          (asends(lines), locs(lines)[0][0], blists(lines)[0][2], blists(lines)[0][5:], binds(lines)[0][1:3]),
          ([applied(1, RING, TAP, 2000, entry=4)], 0, 0, [0, 0], [1, 1]))
    lines = run(bound + [M(RO), "tick 2000", inp(RING, UP), "tick 2010", inp(RING, TAP),
                         M(blst(0, count=8, shift=9, mark=2)), inp(RING, TAP)])
    check("the report-only entry with an uncommitted scroll in its slot: refused 17 (no 10-14); with the cursor lost too, 18"
          " comes first", [l.split()[3] for l in asends(lines)][1:],
          [applied(2, RING, TAP, 2010, entry=4, outcome=2, reason=17, cursor=1).split()[3],
           applied(3, RING, TAP, 2010, entry=4, outcome=2, reason=18, cursor=0xFFFF, mark=2).split()[3]])
    lines = run(bound + [M(RO), "tick 2000", play(0, prog4=16, tag=0x55), "tick 2010", inp(RING, TAP), "loc 0"])
    check("the report-only entry closes nothing: an ordinary instance in its slot keeps drawing, no 114",
          ([l.split()[3][8:12] for l in asends(lines)], locs(lines)[0][:2]), (["9a07"], [1, 0]))

    print("-- C2: the left lens (§6.4 both lenses)")
    lines = run(["lens L"] + bound[1:] + ["tick 2000", inp(RING, UP), "loc 0", "bind", "kcount"])
    check("LEFT fires alike (S, the local instance, the cursor) and sends nothing",
          (len([l for l in lines if l.startswith("send ")]), locs(lines)[0][:2], binds(lines)[0][1:3], kcounts(lines)[-1]),
          (0, [1, 1], [1, 1], [1, 0, 0]))

def hold_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),     # T 8
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    P2 = prog(track([seg(FILL, 3, kind=9)], 2, (10, 10, 20, 8)))     # T 3, the same area, at off4 64 (the press)
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(4, REC), m19(16, P1), m19(64, P2)]
    bound = arm + [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    inp = lambda dev, eid: f"input {dev} {eid} 0"
    tel = lambda lines, nums: [[(lambda pkg: (lambda b: b)(pkg))] for _ in ()] or None
    def telf(lines, nums):
        pkg = bytes.fromhex([l for l in sends(lines) if l.split()[3][8:12] == "fa06"][-1].split()[3])
        out, i = {}, 6
        def v(b, i):
            r = sh = 0
            while True:
                x, i = b[i], i + 1
                r |= (x & 0x7F) << sh; sh += 7
                if not x & 0x80: return r, i
        n, i = v(pkg, 6)
        body, i = pkg[i:i + n], 0
        while i < len(body):
            t, i = v(body, i); x, i = v(body, i); out[t >> 3] = x
        return [out.get(k) for k in nums]
    T_END = 2000 + 7 * 34                                              # step 8 (T) is due at t0 + (T - 1)·P

    print("-- C2: HOLD (§6.4) and telemetry 35-39 (§6.8)")
    lines = run(bound + ["settings " + control(OP_TELEMETRY, 1).hex(), "tick 2000", inp(RING, UP),
                         "settings " + control(OP_TELEMETRY, 2).hex(), "tick 2001", "wake",
                         f"tick {T_END}", "wake", "loc 0", "cnt 0", "plan", "settings " + control(OP_TELEMETRY, 3).hex(),
                         f"tick {T_END + 5000}", "wake"])
    F = [30, 35, 36, 37, 38, 39]
    check("before a fire 30 reads 0 (no thread yet) and 35-39 read 0, 0, absent, 0 and the ids (bit 4); after it the thread"
          " is made, 35 and 36 read 1 and 37 stays absent until"
          " the engine draws its step 1; at step T the local instance holds: drawing at d = T, no 114 owed or sent, field 30's"
          " drawing bit set, the plan has nothing due (forever), and a later wake draws nothing",
          ([telf(lines[:i + 1], F) for i, l in enumerate(lines) if l.startswith("send ") and "fa06" in l][-3:],
           len([l for l in sends(lines) if l.split()[3][8:12] == "9207"]), locs(lines)[0][:3],
           [l for l in lines if l.startswith("plan ")][0].split()[1:3], [l for l in lines if l.startswith("wake ")][-1]),
          ([[0, 0, 0, None, 0, 0b10000], [0x111, 1, 1, None, 0, 0b10000], [0x111, 1, 1, 0, 0, 0b10000]], 0, [1, 1, 8],
           ["0", "-1"], "wake -1"))
    ref = run(arm + ["tick 2000", play(0, prog4=16), f"tick {T_END}", "wake", "ppx 10 10 20 8"])
    fill = bytes([21]) + rect(200, 200, 8, 8) + bytes([9])            # a fill elsewhere: a phone frame
    lines = run(bound + ["tick 2000", inp(RING, UP), f"tick {T_END}", "wake", "ppx 10 10 20 8", "crc", "msg " + fill.hex(),
                         "crc", "ppx 10 10 20 8", "px 10 10 20 8", "loc 0"])
    shadow0 = run(arm + ["px 10 10 20 8"])
    pp = [l.split()[1] for l in lines if l.startswith("ppx")]
    check("a holding local is redrawn by the direct path at a phone frame's present (the panel keeps step T — what a PLAY"
          " shows at its last step — while the shadow keeps the frame before the gesture)",
          (pp, [l.split()[1] for l in lines if l.startswith("px ")], locs(lines)[0][:3], rcs(lines)[-1], gates(lines)[1][2] - gates(lines)[0][2]),
          ([l.split()[1] for l in ref if l.startswith("ppx")] * 2, [l.split()[1] for l in shadow0 if l.startswith("px ")], [1, 1, 8], 0, 1))

    print("-- C2: the stock path and a local instance (§6.2 step 11, D1)")
    PRESS = bset(4, RING, TAP, 0, 0, 0, prog4=64)
    RO = bset(4, RING, TAP, 0, 0, 0, prog4=0xFFFF)
    stockpath = ["fb 0", "msg " + fill.hex(), "fb 1"]
    lines = run(bound + [M(PRESS), "tick 2000", inp(RING, UP)] + stockpath + ["loc 0", "tick 2010", inp(RING, TAP), "loc 0"])
    a = [l.split()[3] for l in asends(lines)]
    check("a present on the stock path (a failed copy) turns a drawing local done and leaves its flag, with no notify; a tap"
          " press is then still refused 17 by it, nothing closed",
          (locs(lines)[0][:2], locs(lines)[1][:2], [x[8:12] for x in a], a[1]),
          ([2, 1], [2, 1], ["9a07"] * 2,
           applied(2, RING, TAP, 2010, entry=4, outcome=2, reason=17, cursor=1, P=(0, 0, 0, 0), prog=64).split()[3]))
    lines = run(bound + [M(RO), "tick 2000", inp(RING, UP)] + stockpath + ["tick 2010", inp(RING, TAP), "loc 0"])
    check("the report-only entry is refused 17 by a done local in its slot too",
          ([l.split()[3] for l in asends(lines)][1:], locs(lines)[0][:2]),
          ([applied(2, RING, TAP, 2010, entry=4, outcome=2, reason=17, cursor=1).split()[3]], [2, 1]))

    print("-- C2: what ends a local instance (§6.4), its bodies (tag S, ordinal 0, CRC 0)")
    w = lambda lines: [l for l in sends(lines) if l.split()[3][8:12] == "9207"]
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2010", play(0, prog4=64, tag=0x99), "loc 0"])
    check("a phone PLAY into its slot closes a drawing local: outcome 1, tag S, END ordinal 0, CRC 0",
          (w(lines), locs(lines)[0][:2]), ([motion(1, 1, 2010, slot=0, tag=1)], [1, 0]))
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2010", "msg " + kf, "loc 0"])
    check("a live keyframe closes it (outcome 1)", (w(lines), locs(lines)[0][0]), ([motion(1, 1, 2010, slot=0, tag=1)], 0))
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2010", m19(4, REC), "loc 0"])
    check("a cache write meeting its first read range closes it (outcome 1)", (w(lines), locs(lines)[0][0]),
          ([motion(1, 1, 2010, slot=0, tag=1)], 0))
    lines = run(bound + ["tick 2000", inp(RING, UP), "msg 0b", "loc 0", "bind"])
    check("mode 11 empties it with no notify", (w(lines), locs(lines)[0][0]), ([], 0))
    lines = run(bound + ["split 1", "msg " + kf, "tick 2000", inp(RING, UP), "split 0", "tick 2001", "wake",
                         M(bset(4, RING, TAP, 0, 0, 0, prog4=0xFFFF)), "settings " + control(OP_TELEMETRY, 1).hex(),
                         "tick 2010", inp(RING, TAP), "settings " + control(OP_TELEMETRY, 2).hex()])
    check("field 37 is the fire's hook entry to its step 1 drawn (a 1,234-µs panel transfer fell between them here); a"
          " report-only fire draws nothing and leaves it",
          [telf(lines[:i + 1], [37]) for i, l in enumerate(lines) if l.startswith("send ") and "fa06" in l][-2:], [[1234], [1234]])
    # C2 F2's last fix round (C2-decisions R.1): a matched entry turns the cycle counter on before its stamp, so the cold
    # first fire after stock stopped it is timed; a counter found stopped at the interval's end still leaves the figure out
    tels = lambda lines: [telf(lines[:i + 1], [37]) for i, l in enumerate(lines) if l.startswith("send ") and "fa06" in l][-1:]
    lines = run(bound + ["trcena 0", "tick 2000", inp(RING, UP), "tick 2001", "wake", "settings " + control(OP_TELEMETRY, 1).hex()])
    check("C2 F2 last fix round: the counter stopped before a matched fire: the fire turns it on, its 115 carries field 16"
          " and field 37 is recorded at its step 1",
          ([l.split()[3] for l in asends(lines)], tels(lines)),
          ([applied(1, RING, UP, 2000, cursor=1, P=(0, 0, 0, 0)).split()[3]], [[0]]))
    lines = run(bound + ["doortrc", "tick 2000", inp(RING, UP), "tick 2001", "wake", "settings " + control(OP_TELEMETRY, 1).hex()])
    check("C2 F2 last fix round: the counter stopped inside the fire's interval (stock's clear at the held-word door): field"
          " 16 is left out, and field 37 is not recorded at its step 1 (the counter still stopped there)",
          ([l.split()[3] for l in asends(lines)], tels(lines)),
          ([applied(1, RING, UP, 2000, cursor=1, P=(0, 0, 0, 0), timed=False).split()[3]], [[None]]))
    lines = run(bound + ["tick 2000", inp(RING, UP), "trcena 0", "tick 2001", "wake", "settings " + control(OP_TELEMETRY, 1).hex()])
    check("C2 F2 last fix round: the counter stopped between the fire and its step 1: field 16 present, field 37 left out",
          ([l.split()[3] for l in asends(lines)], tels(lines)),
          ([applied(1, RING, UP, 2000, cursor=1, P=(0, 0, 0, 0)).split()[3]], [[None]]))

def commit_msg(slot, S, lst, cursor, prog4=16, P=(0, 0, 0, 0)):
    return bytes([26, 3, slot]) + struct.pack("<HBHH4h", S & 0xFFFF, lst, cursor, prog4, *P)
def discard_msg(slot, S, lst, cursor): return bytes([26, 4, slot]) + struct.pack("<HBH", S & 0xFFFF, lst, cursor)
def settle_msg(slot, S, lst, cursor, age): return bytes([26, 5, slot]) + struct.pack("<HBHH", S & 0xFFFF, lst, cursor, age)

def answer_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),     # T 8
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    P2 = prog(track([seg(FILL, 3, kind=9)], 2, (100, 100, 20, 8)))   # T 3, elsewhere, at off4 64
    PS = prog(track([seg(FILL, 3, kind=9)], SELF, (10, 10, 20, 8)))  # a `self` backdrop, at off4 96
    PB = prog(track([seg(FILL, 3, kind=9)], 2, (630, 10, 20, 8)))    # off the panel, at off4 128
    PN = prog(track([seg(FILL, 3, kind=9)], NONE, (10, 10, 20, 8)))  # a `none` backdrop with nothing under it, at off4 160
    PV = prog(track([seg(FILL, 3, kind=16)], 2, (10, 10, 20, 8)))    # a level 16, at off4 192
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND
    progs = [m19(4, REC), m19(16, P1), m19(64, P2), m19(96, PS), m19(128, PB), m19(160, PN), m19(192, PV)]
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf] + progs
    bound = arm + [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    inp = lambda dev, eid: f"input {dev} {eid} 0"
    m114 = lambda lines: [l for l in sends(lines) if l.split()[3][8:12] == "9207"]
    T_END = 2000 + 7 * 34
    def refs_of(setup, msgs):
        cmds = list(setup)
        for m in msgs: cmds += [m, "dmg", "eng"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        return [(r, x["refReason"], e) for r, x, e in zip(rcs(lines)[-len(msgs):], d, words(lines))], m114(lines)
    ref = run(arm + ["tick 2000", play(0, prog4=16), "inst 0", "px 10 10 20 8"])
    END_CRC = [[int(v) for v in l.split()[2:]] for l in ref if l.startswith("inst ")][0][9]
    END_PX = [l.split()[1] for l in ref if l.startswith("px ")][0]

    print("-- C2: COMMIT's check order (§6.5: 4, 1, 3, 14, 9, 15, 12, 5, 2, 12), each with its outcome-2 114")
    C = commit_msg(0, 7, 0, 1)
    got, b = refs_of(lease + ["shadow 0"], [M(C[:-1])])                                                   # no shadow, short
    got2, _ = refs_of(lease + ["settings " + FC_RELEASE.hex()], [M(C[:-1])])                              # short, no lease
    got3, _ = refs_of(["lens R", "tick 1000", "eng claim"], [M(C)])                                       # no lease, held
    got4, _ = refs_of(lease + ["eng claim"], [M(C)])                                                      # held, no DRAW2
    got5, _ = refs_of(lease + ["settings " + control(OP_FLAGS_SET, FLAG_ENGINE).hex()], [M(C)])           # no DRAW2, no ENGINE
    got6, _ = refs_of(lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_BIND).hex()], [M(commit_msg(4, 7, 0, 1))])
    got7, b7 = refs_of(bound, [M(commit_msg(4, 7, 0, 1, prog4=0x3000)), M(commit_msg(0xFF, 7, 0, 1)), M(commit_msg(0, 7, 4, 1)),
                               M(commit_msg(0, 7, 0xFF, 1)), M(commit_msg(0, 7, 0, 8, prog4=0x3000)), M(commit_msg(0, 7, 1, 0)),
                               M(commit_msg(0, 7, 0, 1, prog4=0x3000)), M(commit_msg(0, 7, 0, 1, prog4=96)),
                               M(commit_msg(0, 7, 0, 1, prog4=128)), M(commit_msg(0, 7, 0, 1, prog4=160)),
                               M(commit_msg(0, 7, 0, 1, prog4=192))])
    check("no shadow (4) -> length (1) -> the lease (3) -> the word (14) -> DRAW2 (9) -> ENGINE (15) -> values (12: slot 4, slot"
          " 0xFF, list 4, list 0xFF, cursor 8 of 8 — before a program that would not walk — a list not live: count 0) ->"
          " the walk (5), `self` (5) -> areas (2) -> a `none` backdrop (2) -> step values (12); every refusal leaves the word"
          " IDLE but the held one's",
          got + got2 + got3 + got4 + got5 + got6 + got7,
          [(-1, 4, 0), (-1, 1, 0), (-1, 3, 1), (-1, 14, 1), (-1, 9, 0), (-1, 15, 0)]
          + [(-1, 12, 0)] * 6 + [(-1, 5, 0), (-1, 5, 0), (-1, 2, 0), (-1, 2, 0), (-1, 12, 0)])
    check("each refusal's 114: outcome 2, its reason, the slot and S as the tag (here: slot 4, S 7, reason 12; a COMMIT in 17"
          " bytes carries the slot and S too)", [b7[0], b[0]],
          [motion(1, 2, 1000, slot=4, tag=7, reason=12), motion(1, 2, 1000, slot=0, tag=7, reason=4)])

    print("-- C2: COMMIT (§6.5): adoption, END always, the newest-S rule, outcome 3")
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2001", "wake", "tick 2010", M(commit_msg(0, 1, 0, 1)), "loc 0",
                         "px 10 10 20 8", "blist 0", f"tick {T_END}", "wake", "loc 0", "sendword"])
    check("COMMIT of a drawing local tagged S: END into the shadow (the PLAY's END, its CRC), one outcome-3 body (tag S, ordinal"
          " 0, the adopted instance's steps drawn so far 1 and folded 0), the instance ordinary and still drawing, the cursor"
          " (S the newest fire) 1; at step T it sends its own outcome-0 body carrying COMMIT's CRC and turns done",
          (m114(lines), locs(lines)[0][:2], [l.split()[1] for l in lines if l.startswith("px ")], blists(lines)[0][2], locs(lines)[1][:2],
           sendwords(lines)[0][1]),
          ([motion(1, 3, 2010, slot=0, tag=1, drawn=1, crc=END_CRC), motion(2, 0, T_END, slot=0, tag=1, drawn=2, folded=6, crc=END_CRC)],
           [1, 0], [END_PX], 1, [2, 0], 0))
    lines = run(bound + ["tick 2000", inp(RING, UP), f"tick {T_END}", "wake", "tick 3000", M(commit_msg(0, 1, 0, 1)), "loc 0",
                         "tick 4000", "wake"])
    check("COMMIT of a holding local: it turns done, no body of its own — only the outcome-3 body (drawn 1: step T, 7 passed over)",
          (m114(lines), locs(lines)[0][:2]), ([motion(1, 3, 3000, slot=0, tag=1, drawn=1, folded=7, crc=END_CRC)], [2, 0]))
    lines = run(bound + ["tick 2000", M(commit_msg(0, 9, 0, 5)), "px 10 10 20 8", "blist 0", "loc 0"])
    check("COMMIT with nothing to adopt: END is written all the same, the outcome-3 body says 0 and 0, the cursor is not"
          " written (S 9 is not the list's newest fire: it has none)",
          (m114(lines), [l.split()[1] for l in lines if l.startswith("px ")], blists(lines)[0][2], locs(lines)[0][0]),
          ([motion(1, 3, 2000, slot=0, tag=9, crc=END_CRC)], [END_PX], 0, 0))
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2010", inp(RING, UP), "tick 2020", M(commit_msg(0, 1, 0, 1)), "loc 0",
                         "blist 0"])
    check("a COMMIT older than the newest fire: the newer local in its slot is left drawing, the cursor (2) kept",
          (m114(lines), locs(lines)[0][:2] + locs(lines)[0][4:], blists(lines)[0][2]),
          ([motion(1, 3, 2020, slot=0, tag=1, crc=END_CRC)], [1, 1, 2], 2))
    lines = run(bound + ["tick 2000", play(1, prog4=16, tag=0x77), play(0, prog4=64, tag=0x66), "tick 2010",
                         M(commit_msg(0, 5, 0, 1)), "loc 0", "loc 1"])
    check("COMMIT's close pass over the other slots (a phone instance whose areas meet: outcome 1, sequence 1), then anything"
          " else in its own slot closed (an ordinary instance: outcome 1, sequence 2); sent as the closes in slot order, then"
          " the outcome-3 body",
          ([x.split()[3] for x in m114(lines)], locs(lines)[0][0], locs(lines)[1][0]),
          ([motion(2, 1, 2010, slot=0, tag=0x66, drawn=1, crc=[[int(v) for v in l.split()[2:]] for l in run(arm + ["tick 2000", play(0, prog4=64, tag=0x66), "inst 0"]) if l.startswith("inst ")][0][9]).split()[3],
            motion(1, 1, 2010, slot=1, tag=0x77, drawn=1, crc=END_CRC).split()[3],
            motion(3, 3, 2010, slot=0, tag=5, crc=END_CRC).split()[3]], 0, 0))
    lines = run(lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf] + progs +
                ["tick 2000", M(commit_msg(0, 9, 0, 0)), "dmg"])
    check("COMMIT does not check BIND (§6.5) — but a list not live refuses a cursor (count 0: 12)", (rcs(lines)[-1], dmg(lines)["refReason"]), (-1, 12))

    print("-- C2: DISCARD (§6.5)")
    lines = run(bound + ["bindseq 65534", "tick 2000", inp(RING, UP), "tick 2020", "crc", M(discard_msg(0, 0xFFF0, 0, 4)), "crc",
                         "loc 0", "blist 0"])
    g = gates(lines)
    check("DISCARD ≥ S across the 16-bit wrap: a local tagged 0xFFFF stopped by S 0xFFF0 (outcome 1 with its body), the"
          " cursor set to 4; it presents",
          (m114(lines), locs(lines)[0][0], blists(lines)[0][2], g[1][2] - g[0][2]),
          ([motion(1, 1, 2020, slot=0, tag=0xFFFF)], 0, 4, 1))
    lines = run(bound + ["bindseq 65535", M(bset(1, ANY, DOWN, 1, -1, 1, prog4=64)), M(blst(1, count=8, shift=3)), "tick 2000", inp(RING, UP),
                         inp(RING, DOWN), "loc 0", "loc 1", "tick 2010", M(discard_msg(0xFF, 0xFFFE, 0xFF, 0)), "loc 0", "loc 1",
                         M(discard_msg(0xFF, 2, 0xFF, 0))])
    check("slot 0xFF: every slot; S 0xFFFE stops the locals tagged 0 and 1 (past the wrap: at or after); list 0xFF: no cursor",
          ([x.split()[3] for x in m114(lines)], locs(lines)[0][4], locs(lines)[1][4], locs(lines)[2][0], locs(lines)[3][0]),
          ([motion(1, 1, 2010, slot=0, tag=0).split()[3], motion(2, 1, 2010, slot=1, tag=1).split()[3]], 0, 1, 0, 0))
    lines = run(bound + ["tick 2000", inp(RING, UP), "tick 2010", M(discard_msg(0, 2, 0, 0)), "loc 0"])
    check("a local tagged before S is not stopped (1 < 2)", (m114(lines), locs(lines)[0][:2]), ([], [1, 1]))
    lines = run(bound + ["tick 2000", inp(RING, UP), f"tick {T_END}", "wake", "tick 3000", M(discard_msg(0, 1, 0, 0)), "loc 0"])
    check("a holding local is stopped with its body (outcome 1, drawn 1, folded 7)",
          (m114(lines), locs(lines)[0][0]), ([motion(1, 1, 3000, slot=0, tag=1, drawn=1, folded=7)], 0))
    fill = bytes([21]) + rect(200, 200, 8, 8) + bytes([9])
    lines = run(bound + ["tick 2000", inp(RING, UP), "fb 0", "msg " + fill.hex(), "fb 1", "tick 2010", play(1, prog4=64, tag=0x44),
                         M(discard_msg(0xFF, 1, 0xFF, 0)), "loc 0", "loc 1"])
    check("a done local is emptied silently; an ordinary instance is untouched",
          (m114(lines), locs(lines)[0][0], locs(lines)[1][:2]), ([], 0, [1, 0]))
    lines = run(bound + [M(blst(0, count=8, shift=9)), "blist 0", M(discard_msg(0, 1, 0, 3)), "blist 0"])
    check("DISCARD sets the named list's cursor, clearing lost", [x[2] for x in blists(lines)], [0xFFFF, 3])

    print("-- C2: SETTLE (§6.5)")
    AGE = 256
    lines = run(bound + [M(bset(1, ANY, DOWN, 1, -1, 1, prog4=64)), M(blst(1, count=8, shift=3)), "tick 2000", inp(RING, UP),
                         f"tick {T_END}", "wake", "tick 2300", inp(1, DOWN), "tick 2301", "wake", "blist 0", "blist 1", f"tick {T_END + AGE}", "crc",
                         M(settle_msg(0xFF, 1, 0, 5, AGE)), "crc", "loc 0", "loc 1", "blist 0"])
    g = gates(lines)
    check("SETTLE stops a local held at step T for at least `age` ticks (outcome 1) and leaves a drawing one; the cursor is"
          " kept while a local tagged at or after S still draws in a named slot; it presents (it stopped one)",
          (m114(lines), locs(lines)[0][0], locs(lines)[1][:2], blists(lines)[2][2], g[1][2] - g[0][2]),
          ([motion(1, 1, T_END + AGE, slot=0, tag=1, drawn=1, folded=7)], 0, [1, 1], 1, 1))
    lines = run(bound + ["tick 2000", inp(RING, UP), f"tick {T_END}", "wake", f"tick {T_END + AGE - 1}", "crc",
                         M(settle_msg(0, 1, 0, 5, AGE)), "crc", "loc 0", "blist 0", "engstat", f"tick {T_END + AGE}",
                         M(settle_msg(0, 1, 0, 5, AGE)), "loc 0", "blist 0"])
    g = gates(lines)
    check("one tick younger than `age`: nothing stopped, no present (the gate given back, the panel marked stale), the cursor"
          " kept (a local still draws); at `age` it stops and the cursor is set",
          ([x.split()[3] for x in m114(lines)], locs(lines)[0][:2], blists(lines)[0][2], g[1][2] - g[0][2], g[1][0] - g[0][0],
           g[1][1] - g[0][1], [l for l in lines if l.startswith("engstat")][0].split()[8], locs(lines)[1][0], blists(lines)[1][2]),
          ([motion(1, 1, T_END + AGE, slot=0, tag=1, drawn=1, folded=7).split()[3]], [1, 1], 1, 0, 1, 1, "1", 0, 5))
    t0 = 2 ** 32 - 100
    lines = run(bound + ["settings " + FC_RELEASE.hex(), f"tick {t0}", "settings " + FC_ACQUIRE.hex(),
                         "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf] + progs +
                [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8)), inp(RING, UP), f"tick {(t0 + 7 * 34) % 2 ** 32}", "wake",
                 f"tick {(t0 + 7 * 34 + AGE) % 2 ** 32}", M(settle_msg(0, 1, 0, 5, AGE)), "loc 0"])
    check("SETTLE's age is an unsigned 32-bit difference: across the tick's wrap it still stops at `age`",
          (len(m114(lines)), locs(lines)[0][0]), (1, 0))
    lines = run(bound + [M(blst(0, count=8, shift=9)), M(settle_msg(0xFF, 1, 0, 3, AGE)), "blist 0"])
    check("SETTLE with nothing open sets the named list's cursor, clearing lost", blists(lines)[0][2], 3)
    lines = run(["lens L"] + bound[1:] + ["tick 2000", inp(RING, UP), f"tick {T_END}", "wake", "blist 0",
                                          f"tick {T_END + AGE}", M(settle_msg(0xFF, 0, 0, 0, AGE)), "loc 0", "blist 0", "bind"])
    check("a LEFT-only gesture (a dropped inter-lens answer): LEFT's local held at step T is stopped by a SETTLE from S_low and"
          " its cursor realigned to the phone's (0); its S stays one ahead",
          (blists(lines)[0][2], locs(lines)[0][0], blists(lines)[1][2], binds(lines)[0][1]), (1, 0, 0, 1))

def bind_release_checks(check, kf):
    """The release-point stores (F1 item 7): `bind_live` and S to 0 inside the masked section's IDLE branch and in the
    holder's settlement (FIRMWARE.md §6.3 the empty table, §6.8, §5.11 row 3)."""
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND).hex(), "msg " + kf,
                   m19(4, REC), m19(16, P1)]
    print("-- C2: a release point and the binding table (§6.3 the empty table)")
    lines = run(arm + [M(bset(0, ANY, 4, 0, 1, 0)), M(bset(1, RING, 0, 0, 0, 0, prog4=0xFFFF)), M(blst(0, count=8, shift=5, mark=7)),
                       "bind", "settings " + FC_RELEASE.hex(), "bind", "bentry 0", "blist 0",
                       "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND).hex(),
                       M(bset(9, ANY, 4, 0, 1, 0)), "bind", "bentry 0", "blist 0",
                       M(bclear(5)), "bind", "bentry 0", "bentry 1", "blist 0"])
    b, e, L = binds(lines), bentries(lines), blists(lines)
    check("a release point makes the table not live (field 39 reads 0) and clears nothing itself; a refused mode 27 changes"
          " nothing; the first accepted one (a CLEAR of another entry) empties every entry and list first (count 0, cursor"
          " 0, mark 0, no newest S), then the table is live",
          ([x[0] for x in b], [x[4] for x in b], e[0][0], L[0][1:3], e[1][0], L[1][1:3], e[2][0], e[3][0], L[2]),
          ([1, 0, 0, 1], [0b10001, 0, 0, 0], 1, [8, 5], 1, [8, 5], 0, 0, [0xFFFF, 0, 0, 0, 0, 0, 0]))
    print("-- C2: a release point while mode 27 holds the word (§6.3 the empty table, §5.11 row 3)")
    lines = run(arm + ["door " + FC_RELEASE.hex(), M(bset(0, ANY, 4, 0, 1, 0)), "doorword", "eng", "bind", "bentry 0"])
    check("an FB_RELEASE landing while a SET holds the word finds it held (PENDING); the let-down settles: the word IDLE, the"
          " table not live, S 0 — the SET's own write stands in the entries until the next accepted mode 27 empties them",
          ([int(v) for v in [l for l in lines if l.startswith("doorword")][0].split()[1:]], rcs(lines)[-1],
           [int(v) for v in [l for l in lines if l.startswith("eng ")][0].split()[1:2]], binds(lines)[0][:2], bentries(lines)[0][0]),
          ([1, 1], 0, [0], [0, 0], 1))
    print("-- C2 F2: while `bind_live` is 0 the table is empty for every reader (§6.3; C2-decisions I.1)")
    rearm = ["settings " + FC_RELEASE.hex(), "settings " + FC_ACQUIRE.hex(),
             "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND).hex()]
    staged = arm + [M(bset(0, ANY, 4, 0, 1, 0)), M(blst(0, count=8, shift=5, mark=7)), "blist 0"]
    ans = [commit_msg(0, 1, 0, 1), discard_msg(0xFF, 1, 0, 1), settle_msg(0xFF, 1, 0, 1, 0), discard_msg(0xFF, 1, 0xFF, 1),
           settle_msg(0xFF, 1, 0xFF, 1, 0)]
    cmds = staged + rearm
    for m in ans: cmds += [M(m), "dmg", "blist 0"]
    lines = run(cmds)
    d = [dmg([l]) for l in lines if l.startswith("dmg ")]
    check("after a release point a COMMIT, DISCARD or SETTLE naming list 0 (count 8 and cursor 5 still in the bytes) reads"
          " count 0: refused 12, no cursor written; naming no list (0xFF) they are taken",
          (rcs(lines)[-5:], [x["refReason"] for x in d], [x[1:3] for x in blists(lines)]),
          ([-1, -1, -1, 0, 0], [12, 12, 12, 12, 12], [[8, 5]] * 6))
    lines = run(staged + rearm + [m19(4, REC), m19(16, P1), M(bset(1, ANY, 5, 0, -1, 1)), "dmg", "bind", "bentry 1"])
    check("a re-staging after a release point that binds list 0 to another slot (entry 1, slot 1; the old entry 0 bound it to"
          " slot 0) is taken, the program written again (the release point took the cache): the one-slot-per-list check"
          " reads no entry while the table is not live",
          (rcs(lines)[-1], binds(lines)[0][0], bentries(lines)[0][:1]), (0, 1, [1]))


    lines = run(arm + [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8)), "tick 2000", "input 4 4 0", "bind", "tick 200000",
                       "input 4 4 0", "bind"])
    check("S restarts at a release point: a fire takes 1; the lease lapsed at the next is a release point (refused 3 carrying"
          " S 2), after which field 36 reads 0 and field 35 counts both", (binds(lines)[0][1:3], binds(lines)[1][:3]), ([1, 1], [0, 0, 2]))
    lines = run(arm + [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8)), "door " + FC_RELEASE.hex(), "tick 2000", "input 4 4 0",
                       "doorword", "eng", "bind", "loc 0", "sendword"])
    check("a release point landing while a fire holds the word (the door) finds it held and marks it PENDING; the fire's let-down"
          " settles: the word IDLE, the table not live, S 0, the local instance it opened ended — and the word is down at its"
          " send", ([int(v) for v in [l for l in lines if l.startswith("doorword")][0].split()[1:]], words(lines),
                    binds(lines)[0][:2], locs(lines)[0][0], sendwords(lines)[0][1]),
          ([1, 1], [0], [0, 0], 0, 0))


    tel = lambda *a, **k: f"send 1 9 {telemetry(*a, **k).hex()}"
    lines = run(["lens R", "tick 1000", "settings " + control(OP_FLAGS_SET, FLAG_BIND).hex(), "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_BIND).hex(), "settings " + FC_RELEASE.hex(),
                 "settings " + control(OP_TELEMETRY, 4).hex()])
    check("FLAGS_SET of BIND (bit 4) alone: status 3 without the lease, taken with status 0 with it (it needs ENGINE and DRAW2"
          " only at a fire and at mode 27); a release point clears it", sends(lines),
          [tel(0, 1000, 0, 3, 0, 1), tel(0, 1000, FLAG_BIND, 0, 90000, 1), tel(4, 1000, 0, 0, 0, 1)])


# ---- C2 F2: the vertical-scale draw (FIRMWARE.md §6.6) — written from the contract text --------------------------------
def rle1(pix):
    """v1 tokens for a pixel list, runs crossing rows (count 1..15 in the high nibble, else a count byte)."""
    out, i = bytearray(), 0
    while i < len(pix):
        j = i
        while j < len(pix) and pix[j] == pix[i] and j - i < 255: j += 1
        out += bytes([((j - i) << 4) | pix[i]]) if j - i < 16 else bytes([pix[i], j - i])
        i = j
    return bytes(out)
VW, VH = 6, 5                                       # a 6x5 record whose runs cross rows (rows 2-3: one run of 8 sevens)
VPIX = [1, 1, 2, 2, 3, 3, 4, 4, 4, 0, 0, 5, 7, 7, 7, 7, 7, 7, 7, 7, 9, 9, 0, 0, 10, 11, 12, 13, 14, 15]
VREC = struct.pack("<HH", VW, VH) + rle1(VPIX)
def scale_row(r, h, H): return (2 * r + 1) * h // (2 * H)          # §6.6's row map
def vlut(options):
    top = options & 15
    return [((15 - i if options & 0x20 else i) * top) // 15 for i in range(16)]
def vpaint(region, grid, x0, y0, H, options, clip=(0, 0, 640, 480), w=VW, h=VH, pix=VPIX):
    """The record (w x h, `pix`) drawn H rows tall at (x0, y0) into `grid` (rows of hex digits over `region` = l, t, w, h):
    output row r takes source row (2r + 1)·h / (2H), columns as they are, the LUT of `options`, transparency on the source
    level, clipped to `clip` (l, t, r, b exclusive) and the panel."""
    L, (gl, gt, gw, gh), (cl, ct, cr, cb) = vlut(options), region, clip
    for r in range(H):
        sy, py = scale_row(r, h, H), y0 + r
        for x in range(w):
            v, px = pix[sy * w + x], x0 + x
            if (options & 0x10 and v == 0) or not (max(cl, 0) <= px < min(cr, 640) and max(ct, 0) <= py < min(cb, 480)): continue
            if gl <= px < gl + gw and gt <= py < gt + gh: grid[py - gt][px - gl] = "%x" % L[v]
    return grid
def vgrid(s, region): return [list(s[r * region[2]:(r + 1) * region[2]]) for r in range(region[3])]
def vflat(grid): return "".join("".join(r) for r in grid)
def m28(off4, x, y, options, H, xR=None):
    if xR is None: return bytes([28]) + struct.pack("<HhhBH", off4, x, y, options, H)
    return bytes([0x9C]) + struct.pack("<HhhhBH", off4, x, xR, y, options, H)
def anchor_off(a, h, H): return (h - H) >> 1 if a == 1 else h - H if a == 2 else 0

def vscale_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND).hex(), "msg " + kf, m19(4, VREC)]
    def pxs(lines, word="px"): return [l.split()[1] for l in lines if l.startswith(word + " ")]
    def region_of(x0, y0, H):
        l, t = max(0, x0 - 2), max(0, y0 - 2)
        return (l, t, min(640, x0 + VW + 2) - l, min(480, y0 + H + 2) - t)
    def drawn(msg, x0, y0, H, options, lens="R", clip=(0, 0, 640, 480), pre=()):
        reg = region_of(x0, y0, H)
        q = "px %d %d %d %d" % reg
        lines = run([("lens " + lens) if c == "lens R" else c for c in arm] + list(pre) + [q, msg, q, "dmg"])
        before, after = pxs(lines)
        return (rcs(lines)[-1], dmg(lines)["refReason"], after), (0, 0, vflat(vpaint(reg, vgrid(before, reg), x0, y0, H, options, clip)))

    print("-- C2 F2: mode 28, the record drawn H rows tall (§6.6: row r takes source row (2r + 1)·h / (2H))")
    for H in (1, 2, 3, 5, 7, 12):
        got, want = drawn(M(m28(4, 20, 30, 0x0F, H)), 20, 30, H, 0x0F)
        check(f"H {H} of a 6x5 record whose runs cross rows: each output row is its mapped source row", got, want)
    got, want = drawn(M(m28(4, -2, -3, 0x0F, 9)), -2, -3, 9, 0x0F)
    check("clipped to the panel at its top-left (x -2, y -3, H 9)", got, want)
    got, want = drawn(M(m28(4, 300, 474, 0x0F, 12)), 300, 474, 12, 0x0F)
    check("clipped at the panel's bottom (y 474, H 12)", got, want)
    got, want = drawn(M(m28(4, 50, 60, 0x1F, 7)), 50, 60, 7, 0x1F)
    check("transparency (option bit 4) on the source level: level 0 leaves the shadow", got, want)
    got, want = drawn(M(m28(4, 50, 60, 0x2A, 4)), 50, 60, 4, 0x2A)
    check("options as mode 17: inverse (bit 5) and level 10", got, want)
    for lens, x0 in (("L", 100), ("R", 110)):
        got, want = drawn(M(m28(4, 100, 70, 0x0F, 8, xR=110)), x0, 70, 8, 0x0F, lens=lens)
        check(f"0x9C per lens: lens {lens} draws at its own x ({x0})", got, want)
    clip = bytes([20]) + rect(22, 31, 3, 4)
    got, want = drawn("msg " + batch_hex(clip, m28(4, 20, 30, 0x0F, 12)), 20, 30, 12, 0x0F, clip=(22, 31, 25, 35))
    check("in a batch, under the batch's clip (mode 20)", got, want)
    lines = run(arm + ["px 0 0 6 480", M(m28(4, 0, 0, 0x0F, 2048)), "dmg", "px 0 0 6 480"])
    check("H 2048 is taken and drawn to the panel's end", (rcs(lines)[-1], pxs(lines)[1]),
          (0, vflat(vpaint((0, 0, 6, 480), vgrid(pxs(lines)[0], (0, 0, 6, 480)), 0, 0, 2048, 0x0F))))

    def refs(setup, msgs):
        cmds = list(setup)
        for m in msgs: cmds += [m, "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        return [(r, x["refMode"], x["refReason"]) for r, x in zip(rcs(lines)[-len(msgs):], d)]
    print("-- C2 F2: mode 28's order (§6.6: no shadow 4 -> length 1 -> the lease 3 -> DRAW2 9 -> H 12 -> the record 5)")
    short = m28(4, 0, 0, 0x0F, 0)[:-1]
    check("H 0 and H 2049 are refused 12; a record past the cache 5; H 1 and 2048 taken (the record stays the last refusal's)",
          refs(arm, [M(m28(4, 0, 0, 0x0F, 0)), M(m28(4, 0, 0, 0x0F, 2049)), M(m28(0x4000, 0, 0, 0x0F, 30)),
                     M(m28(4, 0, 0, 0x0F, 1)), M(m28(4, 0, 0, 0x0F, 2048))]),
          [(-1, 28, 12), (-1, 28, 12), (-1, 28, 5), (0, 28, 5), (0, 28, 5)])
    check("each check before the next: no shadow and short (4), short and no lease (1), no lease and no DRAW2 (3), no DRAW2"
          " and H 0 (9), H 0 and a record past the cache (12); a per-lens message of 11 B (1)",
          refs(["lens R", "tick 1000", "shadow 0"], [M(short)]) + refs(["lens R", "tick 1000"], [M(short)]) +
          refs(["lens R", "tick 1000"], [M(m28(4, 0, 0, 0x0F, 0))]) +
          refs(lease + ["msg " + kf, m19(4, VREC)], [M(m28(4, 0, 0, 0x0F, 0))]) +
          refs(arm, [M(m28(0x4000, 0, 0, 0x0F, 0)), M(m28(4, 0, 0, 0x0F, 3, xR=5)[:-1])]),
          [(-1, 28, 4), (-1, 28, 1), (-1, 28, 3), (-1, 28, 9), (-1, 28, 12), (-1, 156, 1)])

    print("-- C2 F2: DRAW's h0, h1, anchor in the engine (§6.6: H eased h0 -> h1; anchor 0 top, 1 centre, 2 bottom)")
    AREA = (300, 100, 40, 40)
    def pd(h0, h1, a, steps=4, **kw): return prog(track([seg(DRAW, steps, src=4, xL=305, y=110, lvl0=15, lvl1=15, h0=h0, h1=h1, anchor=a, **kw)], 2, AREA))
    def area_model(H, a, y=110, x=305):
        g = [["2"] * AREA[2] for _ in range(AREA[3])]
        if H == 0: H, off = VH, 0
        else: off = anchor_off(a, VH, H)
        clip = (AREA[0], AREA[1], AREA[0] + AREA[2], AREA[1] + AREA[3])
        return vflat(vpaint(AREA, g, x, y + off, H, 0x0F, clip))
    q = "%d %d %d %d" % AREA
    for h0, h1, a in ((2, 3, 0), (2, 3, 1), (2, 3, 2), (2, 12, 1), (2, 12, 2), (0, 0, 1)):
        lines = run(arm + [m19(16, pd(h0, h1, a)), "tick 2000", play(0, prog4=16), "px " + q, "ppx " + q])
        H1 = 0 if h1 == 0 else h0 + (((h1 - h0) * (4096 * 1 // 4) + 2048) >> 12)
        check(f"h0 {h0}, h1 {h1}, anchor {a}: END in the shadow H {h1 or 'as stored'} at its anchor; step 1 on the panel H "
              f"{H1 or 'as stored'}", (rcs(lines)[-1], pxs(lines)[0], pxs(lines, "ppx")[0]),
              (0, area_model(h1, a), area_model(H1, a)))
    CAP = (400, 100, 8, 6)
    fills = batch_hex(*[bytes([21]) + rect(CAP[0], CAP[1] + r, CAP[2], 1) + bytes([r + 3]) for r in range(CAP[3])])
    ps = prog(track([seg(DRAW, 2, kind=2, xL=CAP[0], y=CAP[1], lvl0=15, lvl1=15, h0=3, h1=3, anchor=1)], 2, CAP))
    pu = prog(track([seg(DRAW, 2, kind=2, xL=CAP[0], y=CAP[1], lvl0=15, lvl1=15)], 2, CAP))
    lines = run(arm + ["msg " + fills, m19(16, ps), "tick 2000", play(0, prog4=16, cap4=200), "dmg", m19(16, pu),
                       play(0, prog4=16, cap4=200), "dmg", "px %d %d %d %d" % CAP])
    d = [dmg([l]) for l in lines if l.startswith("dmg ")]
    g = [["2"] * CAP[2] for _ in range(CAP[3])]
    cap = [r + 3 for r in range(CAP[3]) for _ in range(CAP[2])]
    vpaint(CAP, g, CAP[0], CAP[1], CAP[3], 0x0F, (400, 100, 408, 106), w=CAP[2], h=CAP[3], pix=cap)
    check("a `self` DRAW with h0/h1 not 0 is refused 12 (a scaled DRAW's source is a record: §6.6, the first review pass);"
          " unscaled it is taken and END draws the capture as stored",
          (rcs(lines)[-3:], d[0]["refReason"], pxs(lines)[0]), ([-1, 0, 0], 12, vflat(g)))

    def prefs(setup, msgs):
        cmds = list(setup)
        for m in msgs: cmds += [m, "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        return [(r, x["refReason"]) for r, x in zip(rcs(lines)[-len(msgs):], d)]
    print("-- C2 F2: the H rule (§6.6: h0 and h1 both 0, or every step's eased H inside 1..2048, else 12) at PLAY")
    cases = [pd(0, 5, 0), pd(5, 0, 0), pd(2049, 2049, 0), pd(1, 2048, 0), pd(1, 2048, 0, steps=2, ease=2, table=0x100),
             pd(1, 10, 0, steps=2, ease=2, table=0x104), pd(0, 0, 2), pd(7, 7, 2, steps=2, ease=2, table=0x104)]
    got = []
    for c in cases:
        got += prefs(arm + [m19(0x100, table(5000, 4096)), m19(0x104, table(-4096, 4096)), m19(16, c)], [play(0, prog4=16)])
    check("h0 0 with h1 5, h0 5 with h1 0, 2049, an overshoot table past 2048, an undershoot below 1: 12; 1 -> 2048, unscaled"
          " with anchor 2, and a constant H under any table: taken", got,
          [(-1, 12)] * 3 + [(0, 0), (-1, 12), (-1, 12), (0, 0), (0, 0)])
    fl = lambda h0, h1, a=0: prog(track([seg(FILL, 4, kind=5, h0=h0, h1=h1, anchor=a)], 2, AREA))
    rv = lambda a: prog(track([seg(REVEAL, 4, kind=3, src=5, dxL=4, dy=4, anchor=a)], 2, AREA))
    got = []
    for c in (fl(7, 7), fl(0, 7), fl(0, 0, 1), rv(2), rv(0)):
        got += prefs(arm + [m19(16, c)], [play(0, prog4=16)])
    check("on a verb other than DRAW, h0/h1 and the anchor stay C1's refusals (C2-decisions I.7): a FILL's h0 = h1 = 7 and"
          " h1 7 are 12, a FILL's and a REVEAL's anchor 1 and 2 are 5; a REVEAL with anchor 0 is taken",
          got, [(-1, 12), (-1, 12), (-1, 5), (-1, 5), (0, 0)])

    print("-- C2 F2: the H rule at a fire and at a COMMIT (12), the parameters substituted first")
    PH = prog(track([seg(DRAW, 4, src=4, xL=305, y=110, lvl0=15, lvl1=15, pref0=pref(11, 0), pref1=pref(12, 1))], 2, AREA))
    bound = arm + [m19(16, PH), M(blst(0, count=8, shift=0, mark=1))]
    inp = f"input {RING} {UP} 0"
    lines = run(bound + [M(bset(0, ANY, UP, 0, 1, 0, params=((0, 0), (0, 5), (0, 0), (0, 0)))), "tick 2000", inp, "blist 0"])
    check("a fire whose parameters give h0 0 and h1 5: refused 12, nothing opened, the cursor kept",
          (asends(lines), blists(lines)[0][2]), ([applied(1, RING, UP, 2000, outcome=2, reason=12, cursor=0)], 0))
    lines = run(bound + [M(bset(0, ANY, UP, 0, 1, 0, params=((0, 3), (0, 3), (0, 0), (0, 0)))), "tick 2000", inp, "tick 2001",
                         "wake", "ppx " + q])
    check("a fire whose parameters give h0 = h1 = 3: drawn, step 1 three rows tall",
          (asends(lines), pxs(lines, "ppx")[0]), ([applied(1, RING, UP, 2000, cursor=1, P=(3, 3, 0, 0))], area_model(3, 0)))
    lines = run(bound + [M(bset(0, ANY, UP, 0, 1, 0)), "tick 2000", inp, M(commit_msg(0, 1, 0, 1, P=(0, 2049, 0, 0))), "dmg",
                         M(commit_msg(0, 1, 0, 1, P=(4, 4, 0, 0))), "dmg", "px " + q])
    d = [dmg([l]) for l in lines if l.startswith("dmg ")]
    check("a COMMIT whose P gives h1 2049 is refused 12; one giving h0 = h1 = 4 writes END four rows tall",
          (rcs(lines)[-2:], [x["refReason"] for x in d], pxs(lines)[0]), ([-1, 0], [12, 12], area_model(4, 0)))

    print("-- C2 F2: RETARGET's restart path clamps H to 1..2048 (§6.6, as levels are, R1.10)")
    PR = prog(track([seg(DRAW, 2, src=4, xL=305, y=110, lvl0=15, lvl1=15, ease=2, table=0x104, pref0=pref(11, 0),
                         pref1=pref(12, 0))], 2, AREA))
    lines = run(arm + [m19(0x104, table(-4096, 4096)), m19(16, PR), "tick 2000", play(0, prog4=16, P=(2, 0, 0, 0)), "ppx " + q,
                       "tick 2010", retarget(0, (10, 0, 0, 0)), "ppx " + q, "tick 2044", "wake", "ppx " + q, "px " + q])
    check("from 2 rows drawn to h1 10 under a table whose E[1] is -4096: step 1 eases to 2 - 8 = -6, clamped to 1 row; step 2"
          " is 10; END 10 (without the clamp the row count would leave the range)",
          (rcs(lines)[-2:], pxs(lines, "ppx"), pxs(lines)[0]),
          ([0, 0], [area_model(2, 0), area_model(1, 0), area_model(10, 0)], area_model(10, 0)))

# ---- C3 F1 (Damage FIRMWARE.md §7.9): flag bit 6 EFFECTS, DamageCaps bit 11, telemetry 40 — written from the contract ----
def effects_flag_checks(check, kf):
    tel = lambda *a, **k: f"send 1 9 {telemetry(*a, **k).hex()}"
    print("-- C3 F1: flag bit 6 EFFECTS (§7.9)")
    lines = run(["lens R", "tick 1000", "settings " + control(OP_FLAGS_SET, FLAG_EFFECTS).hex(),
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_EFFECTS).hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_EFFECTS | FLAG_DRAW2 | FLAG_ENGINE).hex(),
                 "settings " + FC_RELEASE.hex(), "settings " + control(OP_TELEMETRY, 6).hex()])
    check("FLAGS_SET of EFFECTS without the lease is refused (status 3, nothing armed); with it, alone, taken (status 0); with"
          " DRAW2 and ENGINE, taken; a release point clears it; telemetry 40 is sent, 0 with nothing open", sends(lines),
          [tel(0, 1000, 0, 3, 0, 1), tel(0, 1000, FLAG_EFFECTS, 0, 90000, 1),
           tel(0, 1000, FLAG_EFFECTS | FLAG_DRAW2 | FLAG_ENGINE, 0, 90000, 1), tel(6, 1000, 0, 0, 0, 1)])
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_EFFECTS).hex(),
                 "tick 92000", "settings " + control(OP_TELEMETRY, 7).hex()])
    check("a lapsed lease clears EFFECTS with the other flags", sends(lines)[-1], tel(7, 92000, 0, 0, 0, 1))
    lines = run(["lens L", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_EFFECTS).hex(), "dmg"])
    check("the left lens arms it too (read from its context)", (dmg(lines)["flags"], dmg(lines)["status"]), (FLAG_EFFECTS, 0))

# ---- C3 F1 (Damage FIRMWARE.md §7.2): version-2 records, the walk's rules, the context rules — written from the text ----
PIECES, SHRINK, GLYPHS = 4, 5, 6
BNEW, SRC_NEW, SRC_SELF = 0x21, 4, 2
OWN, LAND = 1, 2
def seg2(verb, steps, w0=0, w1=0, aux0=0, aux1=0, **kw):
    # §5.4's 32 B, then w0 · w1 · aux0 · aux1 u16 (40 B, §7.2)
    return seg(verb, steps, **kw) + struct.pack("<HHHH", w0, w1, aux0, aux1)
def prog2(*tracks, flags=0, extra=b"", ntracks=None, z5=0, z6=0):
    # version 2 · tracks · length u16 · flags · 0 · 0 u16 (8 B, §7.2)
    body = b"".join(tracks) + extra
    return (bytes([2, len(tracks) if ntracks is None else ntracks]) + (8 + len(body)).to_bytes(2, "little")
            + bytes([flags, z5]) + struct.pack("<H", z6) + body)

def v2_walk_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])                       # an 8x4 record of level 15 at off4 4
    A = (10, 10, 20, 8)
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf, m19(4, REC)]
    noeff = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, REC)]
    def plays(setup, progs, msg=None):
        """(rc, mode, reason) of a PLAY (or `msg`) of each program, written at off4 16 with every instance closed first"""
        cmds = list(setup)
        for pr in progs: cmds += [close(0xFF), m19(16, pr), msg or play(0), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-3 * len(progs) + 2::3]
        return [(rc, x["refMode"], x["refReason"]) if rc else 0 for rc, x in zip(r, d)]
    fill = lambda **k: track([seg2(FILL, 4, kind=5)], 2, A, **k)
    ok, R5, R2, R12 = 0, (-1, 26, 5), (-1, 26, 2), (-1, 26, 12)

    print("-- C3 F1: a version-2 record (§7.2), the header and EFFECTS")
    check("a version-2 PLAY with EFFECTS clear is refused 5 (malformed unless EFFECTS is armed)", plays(noeff, [prog2(fill())]), [R5])
    check("with EFFECTS armed: a plain version-2 program, an OWN one, OWN with LAND — each taken",
          plays(arm, [prog2(fill()), prog2(fill(), flags=OWN), prog2(fill(), flags=OWN | LAND)]), [ok, ok, ok])
    check("the header: flags bit 2, bit 7, the reserved byte, the reserved u16, LAND without OWN, a length below the 8-B header"
          " — each 5", plays(arm, [prog2(fill(), flags=4), prog2(fill(), flags=0x80), prog2(fill(), z5=1), prog2(fill(), z6=1),
                                    prog2(fill(), flags=LAND), bytes([2, 1, 6, 0, 0, 0])]), [R5] * 6)
    lines = run(arm + [m19(16, prog2(fill())), play(0, P=(0, 0, 0, 0)), "ppx 10 10 20 8"])
    ref = run(arm + [m19(16, prog(track([seg(FILL, 4, kind=5)], 2, A))), play(0), "ppx 10 10 20 8"])
    check("a version-2 FILL draws as its version-1 twin (the 40-B segment read as 32 + 8)",
          [l for l in lines if l.startswith("ppx")], [l for l in ref if l.startswith("ppx")])

    print("-- C3 F1: version-2 segments: pref 14-17, unused fields, the anchor, kinds, backdrops (§7.2)")
    check("pref codes 14-17 name w0, w1, aux0, aux1 on a version-2 segment (substituted 0 here: taken); 18 is 5; 14 on a"
          " version-1 segment is 5",
          plays(arm, [prog2(track([seg2(FILL, 4, kind=5, pref0=pref(c))], 2, A)) for c in (14, 15, 16, 17, 18)]
                     + [prog(track([seg(FILL, 4, kind=5, pref0=pref(14))], 2, A))]), [ok] * 4 + [R5, R5])
    check("w0, w1, aux0 or aux1 not 0 on a FILL, a REVEAL or a WAIT: 5",
          plays(arm, [prog2(track([seg2(FILL, 4, kind=5, w0=1)], 2, A)),
                      prog2(track([seg2(REVEAL, 4, kind=3, src=3, dxL=20, dy=8, aux1=1)], 2, A)),
                      prog2(track([seg2(WAIT, 2, w1=1), seg2(FILL, 2, kind=5)], 2, A)),
                      prog2(track([seg2(FILL, 4, kind=5, aux0=7)], 2, A))]), [R5] * 4)
    D = lambda anchor, **k: prog2(track([seg2(DRAW, 4, src=4, xL=12, y=11, lvl0=15, lvl1=15, anchor=anchor, **k)], 2, A))
    check("a version-2 DRAW's anchor: vertical 1 with horizontal 2 (0x09), horizontal 1 (0x04) taken; vertical 3, horizontal 3,"
          " bit 4 — 5; a version-1 DRAW's anchor 4 — 5; a FILL's anchor 1 — 5",
          plays(arm, [D(0x09), D(0x04), D(0x03), D(0x0C), D(0x10),
                      prog(track([seg(DRAW, 4, src=4, xL=12, y=11, lvl0=15, lvl1=15, anchor=4)], 2, A)),
                      prog2(track([seg2(FILL, 4, kind=5, anchor=1)], 2, A))]), [ok, ok, R5, R5, R5, R5, R5])
    check("on a version-1 record: DRAW kind 4, REVEAL kind 4, the backdrop 0x21 — each 5 (version 1 keeps §5.4's enumerations)",
          plays(arm, [prog(track([seg(DRAW, 4, kind=4, xL=10, y=10, lvl0=15, lvl1=15)], 2, A)),
                      prog(track([seg(REVEAL, 4, kind=4, xL=10, y=10)], 2, A)),
                      prog(track([seg(FILL, 4, kind=5)], BNEW, A))]), [R5] * 3)
    check("a verb above 6, and DRAW kind 3 or 5, REVEAL kind 5, a backdrop 0x22: 5",
          plays(arm, [prog2(track([seg2(7, 4)], 2, A)), D(0, kind=3), D(0, kind=5),
                      prog2(track([seg2(REVEAL, 4, kind=5)], 2, A), flags=OWN),
                      prog2(track([seg2(FILL, 4, kind=5)], 0x22, A))]), [R5] * 5)
    check("no stage limit is left (F5): a uniform layer new and an unscaled SHRINK in an OWN program, a DRAW with w0/w1 (two"
          " axes), with a window (aux0 1, aux1 2 of the 4-row record) and a scaled DRAW of `new` are taken; a GLYPHS segment"
          " naming no cell table is 5 (its walk)",
          plays(arm, [prog2(track([seg2(PIECES, 4, kind=4, aux0=0x0101)], 2, A), flags=OWN),
                      prog2(track([seg2(SHRINK, 4)], NONE, A), flags=OWN),
                      prog2(track([seg2(GLYPHS, 4)], 2, A)),
                      D(0, w0=8, w1=8), D(0, aux0=1, aux1=2),
                      prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=10, y=10, lvl0=15, lvl1=15, h0=8, h1=4)], 2, A), flags=OWN)]),
          [ok, ok, R5, ok, ok, ok])
    check("a DRAW of `self` with a source window (aux0, aux1 not 0) is 5 whatever the stage (§7.5: kinds 2 and 4)",
          plays(arm, [prog2(track([seg2(DRAW, 4, kind=SRC_SELF, xL=10, y=10, lvl0=15, lvl1=15, aux1=2)], 2, A))]), [R5])

    print("-- C3 F1: the context rules (§7.2): OWN, `self`, `new`")
    check("`self` never in an OWN program — its backdrop, a DRAW of it, a REVEAL of it: 5; the same without OWN taken",
          plays(arm, [prog2(track([seg2(FILL, 4, kind=5)], SELF, A), flags=OWN),
                      prog2(track([seg2(DRAW, 4, kind=SRC_SELF, xL=10, y=10, lvl0=15, lvl1=15)], 2, A), flags=OWN),
                      prog2(track([seg2(REVEAL, 4, kind=SRC_SELF, xL=10, y=10)], 2, A), flags=OWN),
                      prog2(track([seg2(FILL, 4, kind=5)], SELF, A))], msg=play(0, cap4=200)), [R5, R5, R5, ok])
    check("`new` only in an OWN program — its backdrop, a DRAW of it, a REVEAL of it: 5 without OWN; each taken with it",
          plays(arm, [prog2(track([seg2(FILL, 4, kind=5)], BNEW, A)),
                      prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=10, y=10, lvl0=15, lvl1=15)], 2, A)),
                      prog2(track([seg2(REVEAL, 4, kind=SRC_NEW, xL=10, y=10)], 2, A)),
                      prog2(track([seg2(FILL, 4, kind=5)], BNEW, A), flags=OWN),
                      prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=10, y=10, lvl0=15, lvl1=15)], 2, A), flags=OWN),
                      prog2(track([seg2(REVEAL, 4, kind=SRC_NEW, xL=10, y=10)], 2, A), flags=OWN)]), [R5] * 3 + [ok] * 3)
    check("a RETARGET of an OWN instance is 12 (§7.2, before the walk); of a plain version-2 instance taken",
          [plays(arm, [prog2(fill(), flags=OWN)], msg=None) == [ok],
           rcs(run(arm + [m19(16, prog2(fill(), flags=OWN)), play(0), retarget(0), "dmg"]))[-1],
           dmg(run(arm + [m19(16, prog2(fill(), flags=OWN)), play(0), retarget(0), "dmg"]))["refReason"],
           rcs(run(arm + [m19(16, prog2(fill())), play(0), retarget(0)]))[-1]], [True, -1, 12, 0])

    print("-- C3 F1: an OWN program at a SET, a fire, a COMMIT (§7.2: 5); a SET's narrower check")
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND | FLAG_EFFECTS
    barm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(4, REC)]
    def sets(setup, progs):
        cmds = list(setup)
        for pr in progs: cmds += [m19(16, pr), M(bset(0, ANY, UP, 0, 1, 0)), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        return [(rc, x["refMode"], x["refReason"]) if rc else 0 for rc, x in zip(rcs(lines)[-2 * len(progs) + 1::2], d)]
    S5 = (-1, 27, 5)
    check("a SET naming an OWN program, one with a `new` backdrop or source: 5; a plain version-2 program: taken; with EFFECTS"
          " clear a version-2 program: 5",
          sets(barm, [prog2(fill(), flags=OWN), prog2(track([seg2(FILL, 4, kind=5)], BNEW, A)),
                      prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=10, y=10, lvl0=15, lvl1=15)], 2, A)), prog2(fill())])
          + sets(lease + ["settings " + control(OP_FLAGS_SET, ALL & ~FLAG_EFFECTS).hex(), "msg " + kf], [prog2(fill())]),
          [S5, S5, S5, 0, S5])
    bound = barm + [m19(16, prog2(fill())), M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    lines = run(bound + ["tick 2000", "input 4 4 0", "loc 0", m19(16, prog2(fill(), flags=OWN)), "input 4 4 0", "loc 0"])
    check("a fire of a plain version-2 program opens its local instance; the program rewritten OWN (the write closes it), the"
          " next fire is refused 5 (outcome 2), nothing opens",
          ([l.split()[3] for l in asends(lines) if l.split()[3][8:12] == "9a07"], [x[0] for x in locs(lines)]),
          ([applied(1, RING, UP, 2000, cursor=1, P=(0, 0, 0, 0)).split()[3],
            applied(2, RING, UP, 2000, reason=5, outcome=2, cursor=1).split()[3]], [1, 0]))
    lines = run(bound + ["tick 2000", "input 4 4 0", m19(64, prog2(fill(), flags=OWN)), M(commit_msg(0, 1, 0, 1, prog4=64)), "dmg"])
    check("a COMMIT naming an OWN program is refused 5", (rcs(lines)[-1], dmg(lines)["refMode"], dmg(lines)["refReason"]), (-1, 26, 5))

    print("-- C3 F1: the none-backdrop rule for a version-2 record (§7.2)")
    REVR = lambda **k: track([seg2(REVEAL, 4, xL=12, y=11, src=4, **k)], NONE, (12, 11, 8, 4))
    TAB = table(2048, 1024, 3000, 4096)                                # E falls at j = 2
    check("a REVEAL with none backdrop over no earlier track: taken in an OWN program (its uncovered part keeps the panel's"
          " picture), 2 without OWN, 2 in OWN with a falling ease table; a DRAW alone with none backdrop in OWN: 2; inside an"
          " earlier track whose backdrop is `new`: taken; one REVEAL between WAITs: taken; two REVEALs in one track: 2 (§7.2,"
          " as ruled: the second's uncovered part would be what a fold never drew)",
          plays(arm + [m19(100, TAB)],
                [prog2(REVR(), flags=OWN), prog2(REVR()), prog2(REVR(ease=2, table=100), flags=OWN),
                 prog2(track([seg2(DRAW, 4, src=4, xL=12, y=11, lvl0=15, lvl1=15)], NONE, (12, 11, 8, 4)), flags=OWN),
                 prog2(track([seg2(WAIT, 4)], BNEW, A), track([seg2(DRAW, 4, src=4, xL=12, y=11, lvl0=15, lvl1=15)], NONE,
                       (12, 11, 8, 4)), flags=OWN),
                 prog2(track([seg2(WAIT, 2), seg2(REVEAL, 4, xL=12, y=11, src=4), seg2(WAIT, 2)], NONE, (12, 11, 8, 4)), flags=OWN),
                 prog2(track([seg2(REVEAL, 2, xL=12, y=11, src=4), seg2(REVEAL, 2, xL=12, y=11, src=4, opt=1)], NONE,
                       (12, 11, 8, 4)), flags=OWN)]), [ok, R2, R2, R2, ok, ok, R2])

    print("-- C3 F1: EFFECTS cleared mid-motion (§7.9: a disarm closes nothing)")
    lines = run(arm + [m19(16, prog2(fill())), "tick 2000", play(0), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(),
                       "tick 2034", "wake", "tick 2068", "wake", "tick 2102", "wake", "inst 0", play(1), "dmg"])
    ins = [[int(v) for v in l.split()[2:]] for l in lines if l.startswith("inst ")]
    check("the open version-2 instance draws on to step T and is done (state 2, d 4); the next version-2 PLAY is refused 5",
          (ins[0][0], ins[0][2], rcs(lines)[-1], dmg(lines)["refReason"]), (2, 4, -1, 5))

# ---- C3 F1 (Damage FIRMWARE.md §7.3): the owning instance, LAND, the held present — written from the contract's text ----
def own_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf]
    AREA = (101, 100, 39, 21)                                          # an odd left edge: x 101..139, rows 100..120
    PO = prog2(track([seg2(FILL, 4, kind=9)], 2, AREA), flags=OWN)     # T 4: the area at level 9 at every step
    PL = prog2(track([seg2(FILL, 4, kind=9)], 2, AREA), flags=OWN | LAND)
    def frame(level, r=(90, 90, 70, 40)): return "msg " + batch_hex(bytes([21]) + rect(*r) + bytes([level]))
    run4 = ["tick 1034", "wake", "tick 1068", "wake", "tick 1102", "wake"]  # steps 2, 3, 4 (step 1 is the PLAY's present)
    def val(lines, w): return [l.split()[1] for l in lines if l.startswith(w + " ")]
    def owns(lines): return [[int(v) for v in l.split()[2:6]] for l in lines if l.startswith("own ")]
    ROW = "fpx 100 100 41 1"                                           # row 100, x 100..140: one pixel each side of the rect
    INSIDE, RING_ = "fpx 101 100 39 21", "fpx 90 90 70 40"
    def ring(lines, w="fpx"):
        """the 70x40 read as rows: True where the pixel lies in the owned rect"""
        return val(lines, w)

    print("-- C3 F1: a phone frame under an owner (§7.3: held inside the owned rect, copied outside)")
    lines = run(arm + [m19(16, PO), "px 90 90 70 40", play(0), "px 90 90 70 40", "own 0", frame(3), ROW, INSIDE, "px 90 90 70 40",
                       "fpx 90 90 70 40"])
    px0, px1, pxf = val(lines, "px")
    fr = val(lines, "fpx")
    check("an OWN PLAY writes nothing into the shadow (no END); the instance owns (state 1, owns 1, version 2, flags 1)",
          (px0 == px1, owns(lines)[0]), (True, [1, 1, 2, 1]))
    check("a phone frame (level 3 over 90..159 x 90..129) under the owner: the owned rect's framebuffer bytes keep step 1 (9),"
          " nibble-exact at its odd left edge; the pixels beside it take the frame", (fr[0], fr[1] == "9" * (39 * 21)),
          ("3" + "9" * 39 + "3", True))
    whole = fr[2]
    outside = all(whole[r * 70 + c] == pxf[r * 70 + c] for r in range(40) for c in range(70)
                  if not (100 <= 90 + r < 121 and 101 <= 90 + c < 140))
    check("everywhere outside the owned rect the framebuffer equals the shadow, which took the frame inside the rect too",
          (outside, pxf[10 * 70 + 11:10 * 70 + 50]), (True, "3" * 39))

    lines = run(arm + [frame(6), m19(16, PO), play(0), "inst 0", "px 101 100 39 21"])
    endcrc = [int(l.split()[2:][9]) for l in lines if l.startswith("inst ")][0]
    check("its END CRC (notify field 8) is the shadow's CRC-32 over its areas taken after the message's closes (§7.3: no END)",
          endcrc, zlib.crc32(packed(val(lines, "px")[0], 39, 21)))

    print("-- C3 F1: done and owning, held across presents; LAND (§7.3)")
    tel = lambda lines: [l for l in sends(lines) if "8a07" not in l.split()[3][:16] and l.split()[3][8:12] == "fa06"]
    lines = run(arm + [m19(16, PO), play(0)] + run4 + ["own 0", frame(3), frame(4), frame(5), INSIDE, "fpx 90 90 70 1",
                       "settings " + control(OP_TELEMETRY, 9).hex(), "msg " + batch_hex(bytes([26, 2, 0])), INSIDE, "own 0",
                       "settings " + control(OP_TELEMETRY, 10).hex()])
    fr = val(lines, "fpx")
    t40 = [run_vectors._fields(bytes.fromhex(l.split()[3]))[-1][2] for l in sends(lines) if l.split()[3][8:12] == "fa06"]
    t40 = [[v for f, wt, v, raw in run_vectors._fields(b) if f == 40] for b in t40]
    check("after step T without LAND the instance is done and keeps owning (state 2, owns 1); three phone frames leave its rect"
          " at step T while the row above takes the last frame (5); telemetry 40 bit 0 while it owns",
          (owns(lines)[0][:2], fr[0] == "9" * 819, fr[1], t40[-2]), ([2, 1], True, "5" * 70, [1]))
    check("a CLOSE ends the mark and its present copies the shadow into the rect that was owned; telemetry 40 then 0",
          (fr[2] == "5" * 819, owns(lines)[1][:2], t40[-1]), (True, [0, 0], [0]))
    lines = run(arm + [m19(16, PL), play(0), frame(3), "tick 1034", "wake", "tick 1068", "wake", INSIDE, "own 0", "tick 1102",
                       "wake", INSIDE, "own 0", "inst 0", frame(6), INSIDE])
    fr = val(lines, "fpx")
    m114 = [l for l in sends(lines) if l.split()[3][8:12] == "9207"]
    check("LAND: steps 1-3 keep the rect at 9 over the frame (3); at step T, on the engine's own refresh (the preserve path,"
          " the shadow present_shadow last published), the shadow is copied in (3), the mark ends and the instance is done, its"
          " last-step notify sent (outcome 0); the next frame is copied whole (6)",
          (fr[0] == "9" * 819, owns(lines)[0][:2], fr[1] == "3" * 819, owns(lines)[1][:2], len(m114), fr[2] == "6" * 819),
          (True, [1, 1], True, [2, 0], 1, True))

    print("-- C3 F1: what ends the mark (§7.3): a cache write's close, the stock path, a keyframe, a release point")
    lines = run(arm + [m19(16, PO), play(0)] + run4 + [m19(16, PO), "own 0", INSIDE, frame(7), INSIDE])
    fr = val(lines, "fpx")
    check("a cache write over the program closes it (the slot empty) and presents nothing: the rect still holds step T; the"
          " next present copies the shadow there", (owns(lines)[0][0], fr[0] == "9" * 819, fr[1] == "7" * 819), (0, True, True))
    lines = run(arm + [m19(16, PO), play(0)] + run4 + ["fb 0", frame(8), "fb 1", "own 0", frame(7), INSIDE])
    check("a present on the stock path (a failed copy) ends the mark of a done owner (state 2, owns 0); the next frame is copied"
          " whole", (owns(lines)[0][:2], val(lines, "fpx")[0] == "7" * 819), ([2, 0], True))
    lines = run(arm + [m19(16, PO), play(0)] + run4 + ["tick 92000", "refresh", "own 0"])
    check("a stock repaint after a lapse nothing has noticed (the stock path) ends it too", owns(lines)[0][:2], [2, 0])
    lines = run(arm + [m19(16, PO), play(0)] + run4 + ["msg " + kf, "own 0", "crc"])
    c = [l.split()[1:3] for l in lines if l.startswith("crc ")][-1]
    check("a live keyframe closes the owner (slot empty) and its present is the whole shadow", (owns(lines)[0][0], c[0] == c[1]),
          (0, True))

    print("-- C3 F1: meeting by the owned rect (§7.3)")
    G2 = prog2(track([seg2(FILL, 4, kind=9)], 2, (100, 100, 10, 10)), track([seg2(FILL, 4, kind=9)], 2, (130, 110, 10, 10)),
               flags=OWN)                                              # owned rect 100..139 x 100..119, a gap between its tracks
    GAP = prog2(track([seg2(FILL, 2, kind=4)], 2, (115, 104, 5, 5)))   # meets neither track, inside the owned rect
    lines = run(arm + [m19(16, G2), m19(64, GAP), play(0), play(1, prog4=64), "own 0", "own 1"])
    lines2 = run(arm + [m19(16, prog2(*[track([seg2(FILL, 4, kind=9)], 2, a) for a in ((100, 100, 10, 10), (130, 110, 10, 10))])),
                        m19(64, GAP), play(0), play(1, prog4=64), "own 0", "own 1"])
    check("a PLAY whose area meets an owner's owned rect (in the gap between its tracks) closes the owner; without OWN the same"
          " two tracks are not met (both stay open)", ([o[:2] for o in owns(lines)], [o[:2] for o in owns(lines2)]),
          ([[0, 0], [1, 0]], [[1, 0], [1, 0]]))
    PB = lambda a: prog2(track([seg2(FILL, 4, kind=12)], 2, a), flags=OWN)
    lines = run(arm + [m19(16, PO), m19(64, PB((130, 110, 30, 30))), m19(96, PB((300, 300, 20, 20))), play(0), play(1, prog4=96),
                       play(2, prog4=64), "own 0", "own 1", "own 2"])
    check("two owners meet when their owned rects intersect: the third PLAY (130..159 x 110..139) closes the first (101..139 x"
          " 100..120) and leaves the second (300..319) owning", [o[:2] for o in owns(lines)], [[0, 0], [1, 1], [1, 1]])

    print("-- C3 F1: a new out half over an earlier owner holds the area (§7.3, the closing present's exception)")
    REV = prog2(track([seg2(REVEAL, 4, kind=3, src=12, xL=101, y=100, dxL=39, dy=21)], NONE, AREA), flags=OWN)   # 5 rows a step
    lines = run(arm + [m19(16, PO), m19(64, REV), play(0)] + run4 + [frame(3), "tick 2000", play(1, prog4=64), "own 0", "own 1",
                       "fpx 101 100 39 5", "fpx 101 105 39 16", "px 101 105 39 16"])
    fr = val(lines, "fpx")
    check("the earlier owner (slot 0, done at step T: 9) is closed by the new out half's PLAY; that present copies nothing into"
          " the area, which the new owner holds: its step 1 reveals rows 100..104 (12) and rows 105..120 keep the earlier"
          " owner's 9 — the shadow there holds the frame (3)",
          ([o[:2] for o in owns(lines)], fr[0], fr[1], val(lines, "px")[0]),
          ([[0, 0], [1, 1]], "c" * 195, "9" * 624, "3" * 624))

    print("-- C3 F1: the held present's host doors (the build spec's F1)")
    lines = run(arm + [m19(16, PO), play(0)] + run4 + ["engstat", "pfail", frame(3), "engstat", INSIDE, "own 0", frame(4), INSIDE])
    st = [int(l.split()[3]) for l in lines if l.startswith("engstat")]
    fr = val(lines, "fpx")
    check("present_shadow's claim failing (the `pfail` door): no rect is recorded, the copy is whole (the rect takes the frame,"
          " 3), field 33 + 1; the mark stands and the next present holds the rect again",
          (st[1] - st[0], fr[0] == "3" * 819, owns(lines)[0][:2], fr[1] == "3" * 819), (1, True, [2, 1], True))
    lines = run(arm + [m19(16, PO), play(0)] + run4 + ["snapdoor " + FC_RELEASE.hex(), frame(3), "doorword", INSIDE, "own 0",
                       "fpx 90 90 70 1", "refresh", "engstat", "dmg"])
    fr = val(lines, "fpx")
    check("a release point between present_shadow's snapshot and the copy (the `snapdoor` door): the rect is left out of that"
          " one copy (still 9) while the rest takes the frame, and the instance has ended; the stock repaint follows (the next"
          " refresh takes the stock path: the panel marked stale, the direct frame no longer active) (§7.14)",
          (val(lines, "doorword")[0], fr[0] == "9" * 819, owns(lines)[0][0], fr[1],
           int([l for l in lines if l.startswith("engstat")][0].split()[8]), dmg(lines)["directActive"]),
          ("1", True, 0, "3" * 70, 1, 0))

# ---- C3 F1 (Damage FIRMWARE.md §7.3, §7.12): the source and the backdrop `new` — against a per-pixel model of the text ----
def new_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf]
    # a varied shadow: 47 stripes 1..3 px wide at odd and even x, each starting a row lower, levels 0..15 (0 included)
    stripes = [bytes([21]) + rect(60 + 3 * i + (i % 2), 60 + (i % 5), 1 + i % 3, 70) + bytes([(i * 7) % 16]) for i in range(47)]
    rows = [bytes([21]) + rect(60, 100 + 2 * j, 150, 1) + bytes([(j * 5 + 3) % 16]) for j in range(6)]
    paint = "msg " + batch_hex(*(stripes + rows))
    A = (81, 70, 57, 41)                                               # an odd left edge and an odd width
    l, t, w, h = A
    rd = "fpx %d %d %d %d" % A
    def val(lines, word): return [x.split()[1] for x in lines if x.startswith(word + " ")]
    def grid(sx): return [list(sx[r * w:(r + 1) * w]) for r in range(h)]
    def lutf(opt, lvl): return [((15 - i if opt & 0x20 else i) * lvl) // 15 for i in range(16)]
    def model(back, S, x, y, lut, transparent, win=None, grid0=None):
        """the area after one step: the backdrop (a level, or `new`: the shadow), then `new` (S, the area's own shadow pixels)
        drawn at (x, y) through `lut` (None: as stored), transparency on the source level, clipped to the area (and `win`)"""
        F = [list(r) for r in S] if back == "new" else [["%x" % back] * w for _ in range(h)]
        cl, ct, cr, cb = win or (l, t, l + w, t + h)
        for Y in range(max(y, ct, t), min(y + h, cb, t + h)):
            for X in range(max(x, cl, l), min(x + w, cr, l + w)):
                v = int(S[Y - y][X - x], 16)
                if transparent and v == 0: continue
                F[Y - t][X - l] = "%x" % (lut[v] if lut else v)
        return "".join("".join(r) for r in F)
    def ease(v0, d, k, n=4): return v0 + ((d * (4096 * k // n) + 2048) >> 12)
    def DN(dx, dy, opt, lvl0, lvl1, back=5):
        return prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=l, y=t, dxL=dx, dy=dy, lvl0=lvl0, lvl1=lvl1, opt=opt)], back, A), flags=OWN)
    away = "msg " + batch_hex(bytes([21]) + rect(400, 400, 10, 10) + bytes([1]))   # a phone frame elsewhere: a direct present
    steps = ["tick 1034", away, rd, "tick 1068", away, rd, "tick 1102", away, rd]

    print("-- C3 F1: DRAW of `new` (§7.3, §7.12's byte table)")
    lines = run(arm + [paint, m19(16, DN(0, 0, 0, 15, 15)), "px %d %d %d %d" % A, play(0), rd])
    check("a DRAW of `new` at rest (x, y the rect's corner, no move, level 15, unscaled) paints the shadow's own picture",
          val(lines, "fpx")[0], val(lines, "px")[0])
    for dx, dy, opt, l0, l1, what in ((3, -2, 0, 15, 6, "an odd move right and up, the level eased 15 -> 6"),
                                      (-5, 1, 0x10, 15, 9, "an odd move left, transparent (a source 0 not drawn)"),
                                      (2, 3, 0x30, 12, 15, "an even move, transparent and inverse"),
                                      (-1, 0, 0x20, 7, 7, "one column left, inverse at level 7")):
        lines = run(arm + [paint, m19(16, DN(dx, dy, opt, l0, l1)), "px %d %d %d %d" % A, play(0), rd] + steps)
        S = grid(val(lines, "px")[0])
        want = [model(5, S, ease(l, dx, k), ease(t, dy, k), lutf(opt, ease(l0, l1 - l0, k)), opt & 0x10) for k in (1, 2, 3, 4)]
        check(f"DRAW `new`, {what}: steps 1-4 equal the per-pixel model (clipped to the area, nibble-exact)", val(lines, "fpx"), want)

    print("-- C3 F1: the backdrop `new` and REVEAL of `new` (§7.3: byte copies)")
    BR = prog2(track([seg2(REVEAL, 4, kind=3, src=12, xL=l, y=t, dxL=w, dy=h)], BNEW, A), flags=OWN)
    lines = run(arm + [paint, m19(16, BR), "px %d %d %d %d" % A, play(0), rd])
    S = grid(val(lines, "px")[0])
    e1 = ease(0, h, 1)
    check("the backdrop `new` under a level REVEAL: the revealed rows at 12, the rest the shadow's own pixels",
          val(lines, "fpx")[0], "".join("".join("c" * w if r < e1 else "".join(S[r])) for r in range(h)))
    RW = prog2(track([seg2(REVEAL, 4, kind=SRC_NEW, xL=l, y=t)], 2, A), flags=OWN)            # wipe from the top
    RS = prog2(track([seg2(REVEAL, 4, kind=SRC_NEW, xL=l, y=t, opt=0x06)], 2, A), flags=OWN)  # slide in from the left (edge 2)
    lines = run(arm + [paint, m19(16, RW), "px %d %d %d %d" % A, play(0), rd, "tick 1034", away, rd])
    S = grid(val(lines, "px")[0])
    want = [model(2, S, l, t, None, 0, win=(l, t, l + w, t + ease(0, h, k))) for k in (1, 2)]
    check("REVEAL of `new`, a wipe from the top: the shadow's own rows in the e rows at the edge, the backdrop level below",
          val(lines, "fpx"), want)
    lines = run(arm + [paint, m19(16, RS), "px %d %d %d %d" % A, play(0), rd, "tick 1034", away, rd])
    S = grid(val(lines, "px")[0])
    want = []
    for k in (1, 2):
        ex = ease(0, w, k)
        want.append(model(2, S, l - (w - ex), t, None, 0, win=(l, t, l + ex, t + h)))
    check("REVEAL of `new`, a slide in from the left: the source moved in by F - e (odd offsets), inside the e columns",
          val(lines, "fpx"), want)

    print("-- C3 F1: `new` reads the live shadow; an owner draws only at k > d (§7.3)")
    lines = run(arm + [paint, m19(16, DN(0, 0, 0, 15, 15)), play(0), "msg " + batch_hex(bytes([21]) + rect(70, 75, 80, 9) + bytes([13])),
                       rd, "px %d %d %d %d" % A, "tick 1034", away, rd])
    f0, f1 = val(lines, "fpx")
    p1 = val(lines, "px")[0]
    check("a phone frame at the step the owner already drew (k = d) changes the shadow under it, and the owned rect keeps step"
          " d (no redraw over the held rect); the next step draws `new` from the live shadow (the frame's rows at 13)",
          (f0 != p1, f1 == p1, p1[5 * w:6 * w].count("d") > 0), (True, True, True))

# ---- C3 F1 (Damage FIRMWARE.md §7.3, §6.2 step 11): refusal 19 — a fire whose close set holds an owning instance ----
def owned_fire_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)))        # the scroll's program, T 4
    PRESS = prog(track([seg(FILL, 2, kind=11)], 2, (95, 95, 10, 10)))   # the tap's, at off4 64
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND | FLAG_EFFECTS
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(4, REC), m19(16, P1), m19(64, PRESS)]
    bound = arm + [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    OWNP = lambda a: prog2(track([seg2(FILL, 4, kind=9)], 2, a), flags=OWN)
    def owns(lines): return [[int(v) for v in l.split()[2:4]] for l in lines if l.startswith("own ")]
    def a115(lines): return [l.split()[3] for l in asends(lines) if l.split()[3][8:12] == "9a07"]
    def m114(lines): return [l for l in sends(lines) if l.split()[3][8:12] == "9207"]
    print("-- C3 F1: refusal 19 (§7.3; §6.2 step 11, before 17's test)")
    lines = run(bound + [m19(200, OWNP((5, 5, 30, 10))), "tick 2000", play(2, prog4=200), "own 2", "input 4 4 0", "own 2", "loc 0",
                         "blist 0"])
    check("a scroll fire whose program meets an owner (slot 2, drawing): refused 19 with fields 10-14, nothing closed (the owner"
          " still drawing and owning, no outcome-1 body), nothing opened, the cursor kept",
          (a115(lines), owns(lines), m114(lines), locs(lines)[0][0], blists(lines)[0][2]),
          ([applied(1, RING, UP, 2000, outcome=2, reason=19, cursor=0, P=(0, 0, 0, 0)).split()[3]], [[1, 1], [1, 1]], [], 0, 0))
    lines = run(bound + [m19(200, OWNP((300, 300, 30, 10))), "tick 2000", play(0, prog4=200), "input 4 4 0", "own 0"])
    check("an owner in the fire's own slot, its areas apart: refused 19, nothing closed",
          (a115(lines), owns(lines)), ([applied(1, RING, UP, 2000, outcome=2, reason=19, cursor=0, P=(0, 0, 0, 0)).split()[3]], [[1, 1]]))
    lines = run(bound + [m19(200, OWNP((300, 300, 30, 10))), "tick 2000", play(2, prog4=200), "input 4 4 0", "own 2", "loc 0"])
    check("an owner elsewhere (another slot, not met): the fire opens its local instance, the owner untouched",
          (a115(lines), owns(lines), locs(lines)[0][:2]),
          ([applied(1, RING, UP, 2000, cursor=1, P=(0, 0, 0, 0)).split()[3]], [[1, 1]], [1, 1]))
    tap = [M(bset(4, RING, TAP, 0, 0, 0, prog4=64))]
    lines = run(bound + tap + [m19(200, OWNP((100, 100, 20, 8))), "tick 2000", "input 4 4 0", play(2, prog4=200),
                               "tick 2010", "input 4 0 0", "own 2", "loc 0"])
    lines2 = run(bound + tap + ["tick 2000", "input 4 4 0", "tick 2010", "input 4 0 0", "loc 0"])
    check("a tap fire whose close set holds an owner (met by its press) and a local instance (its slot): 19, tested before 17;"
          " the same tap without the owner: 17",
          (a115(lines)[-1], owns(lines), locs(lines)[0][:2], a115(lines2)[-1]),
          (applied(2, RING, TAP, 2010, entry=4, outcome=2, reason=19, cursor=1, P=(0, 0, 0, 0), prog=64).split()[3], [[1, 1]], [1, 1],
           applied(2, RING, TAP, 2010, entry=4, outcome=2, reason=17, cursor=1, P=(0, 0, 0, 0), prog=64).split()[3]))
    lines = run(arm + [M(bset(4, RING, TAP, 0, 0, 0, prog4=0xFFFF)), M(blst(0, count=8, shift=0, mark=1)),
                       m19(200, OWNP((5, 5, 30, 10))), "tick 2000", play(0, prog4=200), "input 4 0 0", "own 0"])
    check("a report-only tap fire with an owner in its slot is not tested (outcome 0, no fields 10-14), and closes nothing",
          (a115(lines), owns(lines)), ([applied(1, RING, TAP, 2000, entry=4).split()[3]], [[1, 1]]))

# ---- C3 F1 (Damage FIRMWARE.md §7.12): renderers visit only the output pixels inside their area (a counting door) ----
def clip_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    WREC = bytes([40, 0, 4, 0]) + rle1([15] * 160)                      # a 40x4 record of level 15, at off4 4
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(4, WREC)]
    A = (10, 10, 8, 6)
    def visits(lines): return [int(l.split()[1]) for l in lines if l.startswith("visits ")]
    def fpx(lines): return [l.split()[1] for l in lines if l.startswith("fpx ")]
    print("-- C3 F1: renderers clipped to their area before they walk (§7.12)")
    SC = prog(track([seg(DRAW, 2, src=4, xL=0, y=0, lvl0=15, lvl1=15, h0=600, h1=2048)], 2, A))   # 40 wide, 600..2048 rows tall
    UN = prog(track([seg(DRAW, 2, src=4, xL=-20, y=8, lvl0=15, lvl1=15)], 2, A))                   # 40 wide over an 8-wide area
    for name, pr, n in (("a scaled DRAW 40 px wide and 600..2048 rows tall", SC, 48 + 48),
                        ("an unscaled DRAW 40 px wide, 2 of its rows inside", UN, 48 + 2 * 8)):
        lines = run(arm + [m19(16, pr), "tick 1000", "visits", play(0), "visits", "fpx 10 10 8 6", "tick 1034", "visits", "wake",
                           "visits"])
        v = visits(lines)
        check(f"{name} over an 8x6 area: a paint visits the area's 48 pixels for the backdrop and, for the draw, only its output"
              " pixels inside the area — the PLAY (END into the shadow, then step 1) twice, a step once", (v[1], v[3]), (2 * n, n))
    lines = run(arm + [m19(16, SC), "tick 1000", play(0), "fpx 10 10 8 6"])
    check("the scaled draw covers the area (15 over the backdrop's 2)", fpx(lines), ["f" * 48])

# ---- C3 F2 (Damage FIRMWARE.md §7.3, §7.13; C3-decisions I): the container's destroy through the one new site ----
def destroy_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    LV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15]                # never 14: the stand-in's marker is 14
    paint = "msg " + batch_hex(bytes([21]) + rect(40, 40, 200, 120) + bytes([3]),   # the keyframe has 14s: covered first
                               *[bytes([21]) + rect(60 + 3 * i, 60, 2, 70) + bytes([LV[i % 14]]) for i in range(40)])
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, paint]
    A = (81, 70, 57, 41)
    rd = "fpx %d %d %d %d" % A
    DN = prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=81, y=70, dxL=3, lvl0=15, lvl1=15)], 5, A), flags=OWN)   # reads the shadow
    away = "msg " + batch_hex(bytes([21]) + rect(400, 400, 10, 10) + bytes([1]))
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def owns(lines): return [[int(v) for v in l.split()[2:4]] for l in lines if l.startswith("own ")]
    def dest(lines): return [[int(v) for v in x] for x in val(lines, "destroy")]
    def m114(lines): return [l.split()[3] for l in sends(lines) if l.split()[3][8:12] == "9207"]
    def outcome(body):
        inner = run_vectors._fields(bytes.fromhex(body))[-1][2]
        f = {n: v for n, wt, v, raw in run_vectors._fields(inner)}
        return (f.get(2), f.get(4))
    def marked(lines): return any("e" in x[0] for x in val(lines, "fpx"))
    print("-- C3 F2: the destroy site (§7.3): with EFFECTS armed, every owner ends before the free")
    lines = run(arm + [m19(16, DN), play(0), "tick 1034", "wake", "destroy", "own 0", "tick 1068", "wake", rd, "create",
                       "tick 1080", away, rd, "px %d %d %d %d" % A])
    check("an owner reading `new`, the container destroyed before a preserve-path step: the stock destroy runs once, after the"
          " owner has ended (slot empty, its outcome-1 body sent); the next engine wake draws nothing from the old block (marked"
          " 14 by the stand-in); the new container's first frame is copied whole",
          (dest(lines)[0][0], owns(lines), [outcome(b) for b in m114(lines)], marked(lines),
           val(lines, "fpx")[1][0] == val(lines, "px")[0][0]),
          (1, [[0, 0]], [(0, 1)], False, True))
    lines = run(arm + [m19(16, DN), play(0), "destroy", "create", away, "own 0", rd, "px %d %d %d %d" % A])
    check("the same before a direct present: ended at the destroy, the frame after it copied whole from the new block",
          (owns(lines), marked(lines), val(lines, "fpx")[0][0] == val(lines, "px")[0][0]), ([[0, 0]], False, True))
    lines = run(arm + [m19(16, DN), play(0), "crc", "hold 1", "msg " + batch_hex(bytes([21]) + rect(81, 70, 57, 41) + bytes([9])),
                       "crc", "destroy", "crc", rd])
    pres = [int(l.split()[4]) for l in lines if l.startswith("crc ")]
    gates = [tuple(int(v) for v in l.split()[6].split("/")) for l in lines if l.startswith("crc ")]
    check("a job published and not yet copied at the destroy (the display task held) is copied first: the stand-in runs after"
          " that present, the owned rect left as the owner had it and the rest from the frame; the gate given back (taken and"
          " given alike)", (pres[1] == pres[0], dest(lines)[0][1] == pres[0] + 1, marked(lines), gates[-1][0] == gates[-1][1]),
          (True, True, False, True))
    lines = run(arm + [m19(16, DN), play(0), "hold 1", away, "gate busy 1", "destroy", "gate busy 0", "own 0", "hold 0",
                       "fpx 40 40 200 120", "engstat", "crc"])
    check("the gate not had at the destroy (another holder, the display task held): the pending job is withdrawn, the owner"
          " still ends, the stock destroy still runs; when the display task runs the job's refresh, nothing is copied from the"
          " old block (the owned rect and around it)", (dest(lines)[0][0], owns(lines), marked(lines)), (1, [[0, 0]], False))
    print("-- C3 F3 (C3-decisions K.2): the destroy site keys on an owner being open, not on EFFECTS")
    PO = prog2(track([seg2(FILL, 4, kind=9)], 2, A))                    # not owning
    for flags, what in ((ALL, "set"), (FLAG_DRAW2 | FLAG_ENGINE, "clear")):
        lines = run(arm + [m19(16, PO), play(0), "settings " + control(OP_FLAGS_SET, flags).hex(), "ctxcrc", "destroy",
                           "ctxcrc"])
        c = val(lines, "ctxcrc")
        check(f"with no owner open (a non-owning instance drawing, EFFECTS {what}) the site calls the stock function and"
              " nothing else: no gate take, no claim, not a byte of the context written",
              (dest(lines)[0][0], c[0] == c[1]), (1, True))
    lines = run(arm + [m19(16, DN), play(0), "tick 1034", "wake", "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(),
                       "destroy", "own 0", "tick 1068", "wake", "fpx 40 40 200 120", "create", "tick 1080", away, rd])
    check("an owner open with EFFECTS clear (left by a hand disarm) is ended at the destroy (its outcome-1 body) and no"
          " later step or copy reads the old block",
          (dest(lines)[0][0], owns(lines), [outcome(b) for b in m114(lines)], marked(lines)), (1, [[0, 0]], [(0, 1)], False))
    lines = run(["lens R", "ctxslot 0", "destroy", "ctxany", "ctxslot 1"])
    check("with no context the site makes none (peek, never get) and calls the stock function",
          (dest(lines)[0][0], val(lines, "ctxany")), (1, [["0"]]))

# ---- C3 F2 (Damage FIRMWARE.md §7.12): the fast DRAW path — the path per instance, the kept starts, the renderers ----
def fast_checks(check, kf):
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    def armed(flags): return lease + ["settings " + control(OP_FLAGS_SET, flags).hex(), "msg " + kf]
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def fastbit(lines): return [int(l.split()[10]) for l in lines if l.startswith("own ")]
    def walked(lines): return [int(x[0]) for x in val(lines, "walked")]
    def keeps(lines): return [[int(v) for v in x[3:]] for x in val(lines, "keep")]
    def fbs(lines): return [l.split()[2] for l in lines if l.startswith("crc ")]
    TALL = [r % 15 + 1 if not 10 <= r < 20 else 7 for r in range(64) for _ in range(8)]   # 8 x 64; rows 10-19 one 80-px run
    REC = struct.pack("<HH", 8, 64) + rle1(TALL)
    def both(cmds):
        """the framebuffer CRCs of `cmds` run with every opening walk forced onto the fast path and onto C2's, the fast
        run's fallback count"""
        on, off = run(["fastforce 1"] + cmds + ["fastfall"]), run(["fastforce 2"] + cmds)
        return fbs(on), fbs(off), int(val(on, "fastfall")[0][0]), on
    print("-- C3 F2: the path is the instance's (§7.12)")
    P1 = prog(track([seg(DRAW, 4, src=4, xL=10, y=60, dy=10, lvl0=15, lvl1=15)], 2, (10, 100, 8, 20)))
    ref = fbs(run(armed(FLAG_DRAW2 | FLAG_ENGINE) + [m19(4, REC), m19(64, P1), play(0, prog4=64), "tick 1034", "wake", "crc"]))
    lines = run(armed(FLAG_DRAW2 | FLAG_ENGINE) + [m19(4, REC), m19(64, P1), play(0, prog4=64), "own 0",
                "settings " + control(OP_FLAGS_SET, ALL).hex(), "walked", "tick 1034", "wake", "walked", "own 0", "crc"])
    check("an instance opened with EFFECTS clear runs C2's path to its end: its bit 0, and after EFFECTS is armed its steps"
          " read nothing through the fast path and draw C2's picture", (fastbit(lines), walked(lines)[1], fbs(lines) == ref),
          ([0, 0], 0, True))
    lines = run(armed(ALL) + [m19(4, REC), m19(64, P1), play(0, prog4=64), "own 0",
                "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "walked", "tick 1034", "wake", "walked", "own 0", "crc"])
    check("one opened armed runs the fast path to its end: its bit 1, and after a disarm its steps still read through it,"
          " the same picture", (fastbit(lines), walked(lines)[1] > 0, fbs(lines) == ref), ([1, 1], True, True))
    FB = prog(track([seg(DRAW, 4, src=4, xL=10, y=60, dy=10, lvl0=15, lvl1=15)], 2, (10, 100, 8, 20)))
    lines = run(armed(ALL | FLAG_BIND) + [m19(4, REC), m19(64, FB), M(bset(0, ANY, UP, 0, 1, 0, prog4=64)),
                M(blst(0, count=8, shift=0, mark=1)), "tick 2000", "input 4 4 0", "own 0", "keep 0 0 0"])
    check("a fire with EFFECTS armed opens its local instance on the fast path, its start kept from the fire's own walk",
          (fastbit(lines), keeps(lines)[0][3]), ([1], 30))

    print("-- C3 F2: the kept start (§7.12): inside a token, two records, a RETARGET's restart, the early stop")
    # rows 100..119 shown; y 60 -> 70: the first source row any step shows is 100 - 70 = 30
    lines = run(armed(ALL) + [m19(4, REC), m19(64, P1), play(0, prog4=64), "keep 0 0 0"])
    check("the opening walk keeps the first row any step can show (y 60 -> 70 over rows 100..119: row 30)", keeps(lines)[0][3], 30)
    PT = prog(track([seg(DRAW, 2, src=4, xL=10, y=86, lvl0=15, lvl1=15)], 2, (10, 100, 8, 20)))   # first row 14: in the run
    a, b, ff, on = both(armed(ALL) + [m19(4, REC), m19(64, PT), play(0, prog4=64), "keep 0 0 0", "crc", "tick 1034", "wake", "crc"])
    check("a start inside a token (row 14 of the 80-px run from row 10: 32 pixels passed) draws C2's pixels, with no"
          " fallback", (keeps(on)[0][2], keeps(on)[0][3], a == b, ff), (32, 14, True, 0))
    REC2 = struct.pack("<HH", 6, 40) + rle1([(r * 3) % 16 for r in range(40) for _ in range(6)])
    PTWO = prog(track([seg(DRAW, 3, src=4, xL=10, y=70, dy=8, lvl0=15, lvl1=15),
                       seg(DRAW, 3, src=200, xL=12, y=95, dy=-6, lvl0=15, lvl1=9)], 2, (10, 100, 8, 20)))
    a, b, ff, on = both(armed(ALL) + [m19(4, REC), m19(200, REC2), m19(64, PTWO), play(0, prog4=64), "keep 0 0 0", "keep 0 0 1",
                                       "crc"] + [x for j in range(1, 7) for x in (f"tick {1000 + 34 * j}", "wake", "crc")])
    check("a track of two records keeps a start for each segment and draws each from its own (C2's pixels at every step,"
          " no fallback; the second's y 95 -> 89 over rows 100..119 keeps row 5)", (keeps(on)[0][3], keeps(on)[1][3], a == b, len(a), ff),
          (22, 5, True, 7, 0))
    PR = prog(track([seg(DRAW, 4, src=4, xL=10, y=0, dy=0, lvl0=15, lvl1=15, pref0=pref(4, 0), pref1=pref(8, 1))], 2, (10, 100, 8, 20)))
    cmds = armed(ALL) + [m19(4, REC), m19(64, PR), play(0, prog4=64, P=(60, 10, 0, 0)), "keep 0 0 0", "crc", "tick 1034", "wake",
                         "crc", retarget(0, P=(60, 30, 0, 0)), "keep 0 0 0", "crc"] + [x for j in range(1, 5) for x in (f"tick {1034 + 34 * j}", "wake", "crc")]
    a, b, ff, on = both(cmds)
    check("a RETARGET whose restart shows rows the opening steps never showed (y up to 90: row 10, above the opening's 30)"
          " walks again and keeps the new start: C2's pixels at every step, no fallback",
          (keeps(on)[0][3], keeps(on)[1][3], a == b, ff), (30, 10, True, 0))
    PS = prog(track([seg(DRAW, 2, src=4, xL=10, y=-60, lvl0=15, lvl1=15, h0=192, h1=192)], 2, (10, 100, 8, 20)))  # H = 3h
    a, b, ff, on = both(armed(ALL) + [m19(4, REC), m19(64, PS), "walked", play(0, prog4=64), "walked", "crc", "tick 1034", "wake", "crc"])
    check("a scaled draw (H 192 = 3h) whose last output row inside the area takes a source row three output rows share: C2's"
          " pixels (the early stop not a row early), no fallback", (a == b, ff), (True, 0))
    PW = prog(track([seg(DRAW, 2, src=4, xL=10, y=0, lvl0=15, lvl1=15, h0=256, h1=256)], 2, (10, 0, 8, 256)))       # H = 4h
    lines = run(["fastforce 1"] + armed(ALL) + [m19(4, REC), m19(64, PW), play(0, prog4=64), "walked", "tick 1034", "wake", "walked"])
    check("a source row is decoded once a step: the PLAY (END, then step 1) walks the stream twice and a step once (its"
          f" {len(rle1(TALL))} B), drawing the whole record four rows tall a row — not once an output row",
          walked(lines), [2 * len(rle1(TALL)), len(rle1(TALL))])
    lines = run(["fastforce 1", "keepcut 3"] + armed(ALL) + [m19(4, REC), m19(64, P1), "fpx 0 90 30 40", play(0, prog4=64),
                "fpx 0 90 30 40"])
    f0, f1 = [x[0] for x in val(lines, "fpx")]
    inside = lambda f: "".join(f[r * 30 + 10:r * 30 + 18] for r in range(10, 30))
    outside = lambda f: "".join(f[r * 30 + c] for r in range(40) for c in range(30) if not (10 <= c < 18 and 10 <= r < 30))
    check("a kept length cut short (a host door: 3 B) ends the draw where the stream runs out: nothing written outside the"
          " area, the area's rows past the cut at the backdrop (2)", (outside(f0) == outside(f1), inside(f1)[-8:]), (True, "2" * 8))

    print("-- C3 F2: the engine with the fast path forced on and off, random programs with RETARGETs (§7.13's twice-run, wider)")
    rnd = random.Random(20261119)
    same = ran = accepted = retargeted = 0
    fallbacks = 0
    for n in range(160):
        w, h = rnd.randint(1, 40), rnd.randint(1, 120)
        pix = []
        while len(pix) < w * h: pix += [rnd.randrange(16)] * rnd.choice((1, 2, 5, 9, 17, 40, 300))
        rec = struct.pack("<HH", w, h) + rle1(pix[:w * h])
        al, at = rnd.randint(0, 600), rnd.randint(0, 440)
        area = (al, at, rnd.randint(1, min(40, 640 - al)), rnd.randint(1, min(40, 480 - at)))
        verb = rnd.choice((DRAW, DRAW, DRAW, REVEAL))
        H = rnd.choice((0, 0, rnd.randint(1, 3 * h)))
        kw = dict(src=4, xL=area[0] + rnd.randint(-w, area[2]), y=0, lvl0=rnd.randint(0, 15), lvl1=rnd.randint(0, 15),
                  pref0=pref(4, 0), pref1=pref(8, 1), ease=rnd.randint(0, 1))
        if verb == DRAW:
            kw.update(dxL=rnd.randint(-20, 20), opt=rnd.choice((0, 0x10, 0x20, 0x30)), h0=H, h1=H and rnd.randint(1, 3 * h),
                      anchor=rnd.randint(0, 2) if H else 0)
        else:
            kw.update(opt=rnd.randint(0, 7), lvl0=0, lvl1=0)
        segs = ([seg(WAIT, rnd.randint(1, 2))] if rnd.random() < 0.3 else []) + [seg(verb, rnd.randint(2, 6), **kw)]
        pr = prog(track(segs, rnd.randrange(16), area))
        P0 = area[1] + rnd.randint(-h - (H or 0), area[3])
        P1 = rnd.randint(-60, 60)
        cmds = armed(ALL) + [m19(4, rec), m19(400, pr), "tick 1000", play(0, period=20, prog4=400, P=(P0, P1, 0, 0)), "crc"]
        t = 1000
        rt = rnd.randint(1, 5)
        for j in range(1, 9):
            t += rnd.choice((10, 20, 20, 40))
            cmds += [f"tick {t}", "wake", "crc"]
            if j == rt: cmds += [retarget(0, P=(area[1] + rnd.randint(-h - (H or 0), area[3]), rnd.randint(-60, 60), 0, 0)), "crc"]
        on, off = run(["fastforce 1"] + cmds + ["fastfall"]), run(["fastforce 2"] + cmds)
        ran += 1
        accepted += rcs(on)[3] == 0
        retargeted += rcs(on)[-1] == 0 and rcs(on)[3] == 0
        fallbacks += int(val(on, "fastfall")[0][0])
        same += fbs(on) == fbs(off)
    print(f"  note  {ran} random programs, {accepted} accepted, {retargeted} with their RETARGET taken")
    check("every random program draws C2's framebuffer at every step with the fast path forced on as forced off, the"
          " RETARGET restarts included, and no draw fell back to the stream's start", (same, fallbacks), (ran, 0))
    print("-- C3 F2: the renderers' differential test (host_fast_diff)")
    lines = run(["fastdiff 1 20000", "fastdiff 1001 20000"])
    d = [[int(v) for v in x] for x in val(lines, "fastdiff")]
    for seed, x in zip((1, 1001), d):
        print(f"  note  seed {seed}: {x[0]} cases, {x[3]} scaled, {x[4]} from a start below row 0; mismatches {x[1]}")
    check("the fast renderer against C2's on 40,000 random cases (records up to 640 x 2048, clips, offsets past the panel,"
          " scales to 2048, levels, inversion, transparency, kept starts at and above the first shown row): no byte differs",
          [x[1] for x in d], [0, 0])

# ---- C3 F3 (Damage FIRMWARE.md §7.2, §7.4, §7.5, §7.6's hash): PIECES and SHRINK — a model written from the text, the fold
# invariant, the refusals ----
def _u32(x): return x & 0xFFFFFFFF
def _s32(x): x &= 0xFFFFFFFF; return x - (1 << 32) if x & 0x80000000 else x
def _s16(x): x &= 0xFFFF; return x - 0x10000 if x & 0x8000 else x
def hh(x):
    x = _u32(x); x ^= x >> 16; x = _u32(x * 0x7FEB352D); x ^= x >> 15; x = _u32(x * 0x846CA68B); x ^= x >> 16; return x
def H2(s, a): return hh(_u32(s) ^ hh(_u32(a) ^ 0x9E3779B9))
def H3(s, a, b): return hh(H2(s, a) ^ hh(_u32(b) ^ 0x85EBCA6B))
def _mul(a, b): return _s32(a * b)                                       # §7.2: 32-bit, wrapping, read as s32
def _mul12(a, b): return _s32(a * b + 2048) >> 12
def _E(ease, n, j, tab=None):
    if j == 0 or n == 0: return 0
    j = min(j, n)
    if ease == 0: return 4096 * j // n
    if ease == 1: r = n - j; return 4096 - (4096 * r * r) // (n * n)
    return tab[min(j, len(tab)) - 1]
def drop_order(n):
    m = 0
    while (1 << m) < n: m += 1
    out = []
    for t in range(1 << m):
        i = int(format(t, f"0{m}b")[::-1], 2) if m else 0
        if i < n: out.append(i)
    return out

class Mover:
    """one in-place segment between WAITs: `pre` steps of WAIT before it, its own n steps"""
    def __init__(self, pre, n, ease=0, tab=None, lvl0=15, lvl1=15):
        self.pre, self.n, self.ease, self.tab, self.lvl0, self.lvl1 = pre, n, ease, tab, lvl0, lvl1
    def j(self, k): return 0 if k <= self.pre else min(k - self.pre, self.n)
    def e(self, k): return _E(self.ease, self.n, self.j(k), self.tab)
    def L(self, k): return 15 if k == 0 else self.lvl0 + _mul12(self.lvl1 - self.lvl0, self.e(k))
    def G(self, b, k):
        G = list(range(16)); prev = self.L(b)
        for t in range(b + 1, k + 1):
            L = self.L(t); G = [0 if prev == 0 else min(15, (v * L) // prev) for v in G]; prev = L
        return G

def pieces_old_model(base, area, mv, b, k, gw, gh, model, vac, x=0, y=0, dx=0, dy=0, f1=4096, seed=0):
    """§7.4's layer old from base step b to k: `base` a dict (x, y) -> level over the area"""
    l, t, w, h = area
    xs = [l + (i * w) // gw for i in range(gw + 1)]; ys = [t + (j * h) // gh for j in range(gh + 1)]
    def D(i, j, kk):
        f = _mul12(f1, mv.e(kk)) if kk else 0                                 # f0 = 0
        if model == 0: return _mul12(dx, f), _mul12(dy, f)
        if model == 1:
            cx, cy = (xs[i] + xs[i + 1]) >> 1, (ys[j] + ys[j + 1]) >> 1
            return _mul12(cx - x, f), _mul12(cy - y, f)
        r = H3(seed, j * gw + i, 0); rx, ry = _s16(r & 0xFFFF), _s16(r >> 16)
        return _mul(rx, _mul12(dx, f)) >> 15, _mul(ry, _mul12(dy, f)) >> 15
    G = mv.G(b, k)
    out = {}
    clip = lambda x0, y0, x1, y1: (max(x0, l), max(y0, t), min(x1, l + w), min(y1, t + h))
    for qy in range(t, t + h):
        for qx in range(l, l + w):
            v = vac
            for j in range(gh):
                for i in range(gw):
                    (bx, by), (kx, ky) = D(i, j, b), D(i, j, k)
                    mx0, my0, mx1, my1 = clip(xs[i] + kx, ys[j] + ky, xs[i + 1] + kx, ys[j + 1] + ky)
                    if not (mx0 <= qx < mx1 and my0 <= qy < my1): continue
                    sx, sy = qx - (kx - bx), qy - (ky - by)
                    bx0, by0, bx1, by1 = clip(xs[i] + bx, ys[j] + by, xs[i + 1] + bx, ys[j + 1] + by)
                    if bx0 <= sx < bx1 and by0 <= sy < by1: v = G[base[(sx, sy)]]
            out[(qx, qy)] = v
    return out

def shrink_model(base, area, mv, b, k, w0, w1, h0, h1, anchor, vac):
    """§7.5's SHRINK from base step b to k"""
    l, t, Wa, Ha = area
    def size(kk, full, s0, s1): return full if kk == 0 or (s0 | s1) == 0 else s0 + _mul12(s1 - s0, mv.e(kk))
    Wb, Wk, Hb, Hk = size(b, Wa, w0, w1), size(k, Wa, w0, w1), size(b, Ha, h0, h1), size(k, Ha, h0, h1)
    at = lambda a, full, sz: (full - sz) >> 1 if a == 1 else full - sz if a == 2 else 0
    def places(full, sz, a):
        kept = sorted(drop_order(full)[:sz]); o = at(a, full, sz)
        return {R: o + r for r, R in enumerate(kept)}
    rowsk, rowsb = places(Ha, Hk, anchor & 3), places(Ha, Hb, anchor & 3)
    colsk, colsb = places(Wa, Wk, anchor >> 2), places(Wa, Wb, anchor >> 2)
    inv_r = {v: R for R, v in rowsk.items()}; inv_c = {v: C for C, v in colsk.items()}
    G = mv.G(b, k)
    out = {}
    for qy in range(Ha):
        for qx in range(Wa):
            if qy in inv_r and qx in inv_c:
                out[(l + qx, t + qy)] = G[base[(l + colsb[inv_c[qx]], t + rowsb[inv_r[qy]])]]
            else:
                out[(l + qx, t + qy)] = vac
    return out

def f3_checks(check, kf):
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    LV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15]
    paint = "msg " + batch_hex(bytes([21]) + rect(0, 0, 640, 480) + bytes([2]),
                               *[bytes([21]) + rect(30 + 5 * i + (i % 3), 20 + (i * 7) % 40, 1 + i % 4, 200) + bytes([LV[i % 14]]) for i in range(60)],
                               *[bytes([21]) + rect(20, 30 + 9 * r, 400, 1 + r % 3) + bytes([(r * 5) % 16]) for r in range(20)])
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, paint]
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def grid(hexs, area):
        l, t, w, h = area
        return {(l + c, t + r): int(hexs[r * w + c], 16) for r in range(h) for c in range(w)}
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    def P(seg, area, back=NONE, extra=()): return prog2(track([seg], back, area), *extra, flags=OWN)
    def play_steps(prog, area, T, wakes, period=34):
        """PLAY at tick 1000 (its present draws step 1), then a wake at each tick in `wakes`; the area before, and after each"""
        rd = "fpx %d %d %d %d" % area
        cmds = arm + [rd, m19(16, prog), "tick 1000", play(0, period=period), rd]
        for tk in wakes: cmds += [f"tick {tk}", "wake", rd]
        lines = run(cmds)
        return [x[0] for x in val(lines, "fpx")], rcs(lines)[-1]          # the PLAY's rc
    def steps_of(wakes, T, period=34):
        d, out = 1, [1]
        for tk in wakes:
            k = min(T, 1 + (tk - 1000) // period)
            if k > d: d = k
            out.append(d)
        return out
    every = lambda T: [1000 + 34 * j for j in range(1, T)]

    print("-- C3 F3: the hash's values (§7.6)")
    check("h, H2, H3 at the ten values the text gives",
          [hh(0), hh(1), hh(0xFFFFFFFF), hh(0x12345678), H2(0, 0), H2(1, 0), H2(0x10001, 7), H3(0, 0, 0), H3(5, 3, 9), H3(0xBEEF, 12, 1)],
          [0, 0x688990C0, 0x6768824A, 0xF5E71C96, 0xAE6F80F1, 0xA07C7A97, 0x2EC199FE, 0xB015CF54, 0x848366AC, 0xB056A444])
    check("the drop orders at n = 1, 5, 6, 12 (§7.5)", [drop_order(n) for n in (1, 5, 6, 12)],
          [[0], [0, 4, 2, 1, 3], [0, 4, 2, 1, 5, 3], [0, 8, 4, 2, 10, 6, 1, 9, 5, 3, 11, 7]])

    print("-- C3 F3: PIECES layer old against §7.4's function, every step")
    A = (41, 30, 57, 45)
    cases = [
        ("uniform, an odd dx right and dy up, the vacate level 6, the level ramp 15 -> 7 (G)",
         dict(model=0, gw=1, gh=1, dx=13, dy=-9, vac=6, lvl1=7), 6),
        ("uniform per-lens dx (xL/xR differ: the left lens here)", dict(model=0, gw=1, gh=1, dx=-21, dy=4, vac=0, lvl1=15), 5),
        ("radial 4x3 tiles outward from inside the area, f1 4096", dict(model=1, gw=4, gh=3, x=60, y=50, vac=1, lvl1=15), 6),
        ("radial 8x6 tiles from outside the area, f1 6000, ramp 15 -> 3", dict(model=1, gw=8, gh=6, x=20, y=95, vac=12, f1=6000, lvl1=3), 4),
        ("random slices (gw 1, dy 0), 9 of them, seed 77", dict(model=2, gw=1, gh=9, dx=40, vac=4, seed=77, lvl1=15), 6),
    ]
    for what, kw, n in cases:
        mv = Mover(0, n, 0, None, 15, kw.get("lvl1", 15))
        seg = seg2(PIECES, n, kind=0, src=kw["vac"], xL=kw.get("x", 0), xR=kw.get("x", 0) + 3, y=kw.get("y", 0),
                   dxL=kw.get("dx", 0), dxR=kw.get("dx", 0) + 2, dy=kw.get("dy", 0), lvl0=15, lvl1=kw.get("lvl1", 15),
                   h0=kw.get("seed", 0), w1=kw.get("f1", 4096), aux0=kw["gw"] | (kw["gh"] << 8), aux1=kw["model"])
        pics, r = play_steps(P(seg, A), A, n, every(n))
        if r != 0:
            check(f"PIECES layer old, {what}: the PLAY is taken", r, 0); continue
        base = grid(pics[0], A); want = []
        for k in range(1, n + 1):
            out = pieces_old_model(base, A, mv, k - 1, k, kw["gw"], kw["gh"], kw["model"], kw["vac"], kw.get("x", 0), kw.get("y", 0),
                                   kw.get("dx", 0), kw.get("dy", 0), kw.get("f1", 4096), kw.get("seed", 0))
            want.append(flat(out, A)); base = out
        check(f"PIECES layer old, {what}: steps 1..{n} equal the text's function (b = d each step)", pics[1:], want)

    print("-- C3 F3: SHRINK against §7.5's function, every step and every anchor")
    B = (60, 40, 37, 23)
    for (w0, w1, h0, h1, what) in ((0, 0, 23, 5, "rows to 5"), (37, 9, 0, 0, "columns to 9"), (37, 0, 23, 0, "both to 0"),
                                   (30, 12, 20, 7, "both, from below the area's size")):
        for anchor in (0x0, 0x5, 0xA, 0x9, 0x6):
            n = 5
            mv = Mover(0, n, 1, None, 15, 9)
            seg = seg2(SHRINK, n, ease=1, src=11, lvl0=15, lvl1=9, h0=h0, h1=h1, w0=w0, w1=w1, anchor=anchor)
            pics, r = play_steps(P(seg, B), B, n, every(n))
            base = grid(pics[0], B); want = []
            for k in range(1, n + 1):
                out = shrink_model(base, B, mv, k - 1, k, w0, w1, h0, h1, anchor, 11); want.append(flat(out, B)); base = out
            check(f"SHRINK {what}, anchor {anchor:#x}: steps 1..{n} equal the text's function", pics[1:], want)

    print("-- C3 F3: the fold invariant — schedules that draw different steps end alike (§7.2)")
    rnd = random.Random(31)
    progs = [
        ("PIECES uniform", seg2(PIECES, 8, kind=0, src=3, dxL=-30, dxR=-28, dy=17, lvl0=15, lvl1=5, w1=4096, aux0=0x0101, aux1=0), A, 8),
        ("PIECES radial 5x4", seg2(PIECES, 8, kind=0, src=1, xL=70, xR=70, y=52, lvl0=15, lvl1=15, w1=5000, aux0=5 | (4 << 8), aux1=1), A, 8),
        ("PIECES random slices", seg2(PIECES, 7, kind=0, src=9, dxL=50, dxR=48, lvl0=15, lvl1=11, h0=4242, w1=4096, aux0=1 | (11 << 8), aux1=2), A, 7),
        ("SHRINK rows, centre", seg2(SHRINK, 8, src=0, lvl0=15, lvl1=15, h0=23, h1=2, anchor=1), B, 8),
        ("SHRINK columns, right", seg2(SHRINK, 6, ease=1, src=5, lvl0=15, lvl1=8, w0=37, w1=3, anchor=8), B, 6),
        ("SHRINK both, bottom-centre", seg2(SHRINK, 9, src=7, lvl0=12, lvl1=3, w0=37, w1=11, h0=23, h1=6, anchor=6), B, 9),
    ]
    later = ("SHRINK unscaled (a dim) under a FILL repainted at every step", seg2(SHRINK, 6, src=0, lvl0=15, lvl1=4), B, 6)
    folds = []
    for name, seg, area, n in progs + [later]:
        extra = (track([seg2(FILL, n, kind=14)], NONE, (area[0] + 3, area[1] + 2, 8, 6)),) if name.startswith("SHRINK unscaled") else ()
        pr = P(seg, area, extra=extra)
        a_pics, ra = play_steps(pr, area, n, every(n))
        alike = True
        for trial in range(6):
            sub = sorted(rnd.sample(every(n), rnd.randint(0, n - 1)))
            if every(n)[-1] not in sub: sub.append(every(n)[-1])
            b_pics, rb = play_steps(pr, area, n, sub)
            sa, sb = steps_of(every(n), n), steps_of(sub, n)
            common = {k: a_pics[i + 1] for i, k in enumerate(sa)}
            for i, k in enumerate(sb):
                if common.get(k) != b_pics[i + 1]: alike = False
        folds.append((name, ra == 0, alike))
    check("for each in-place program (each model, radial tiles, slices, both SHRINK axes, anchors, a later track that repaints"
          " what it painted), 6 random schedules each: the framebuffer at every common step and at step T equals the"
          " every-step schedule's (each PLAY taken)", [(f[1], f[2]) for f in folds], [(True, True)] * len(folds))

def f3_refusal_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    A = (40, 30, 60, 40)
    def plays(progs, extra=()):
        cmds = list(arm) + list(extra)
        for pr in progs: cmds += [close(0xFF), m19(16, pr), play(0), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-3 * len(progs) + 2::3]
        return [x["refReason"] if rc else 0 for rc, x in zip(r, d)]
    def PO(**kw):                                   # PIECES layer old, uniform unless told
        base = dict(kind=0, src=3, dxL=10, dxR=10, lvl0=15, lvl1=15, w1=4096, aux0=0x0101, aux1=0)
        base.update(kw); n = base.pop("steps", 4)
        return prog2(track([seg2(PIECES, n, **base)], NONE, A), flags=OWN)
    def PN(**kw):                                   # PIECES layer new
        base = dict(kind=SRC_NEW, src=0, dxL=10, dxR=10, lvl0=15, lvl1=15, w0=4096, w1=0, aux0=0x0101, aux1=0)
        base.update(kw); n = base.pop("steps", 4)
        return prog2(track([seg2(PIECES, n, **base)], 2, A), flags=OWN)
    def SH(**kw):
        base = dict(src=0, lvl0=15, lvl1=15, h0=40, h1=10)
        base.update(kw); n = base.pop("steps", 4)
        return prog2(track([seg2(SHRINK, n, **base)], kw.pop("back", NONE) if "back" in kw else NONE, A), flags=OWN)
    print("-- C3 F3: PIECES' refusals (§7.2, §7.4): each fails its own check")
    check("taken: layer old uniform, radial, random slices; layer new uniform, radial, random with stagger 2",
          plays([PO(), PO(aux0=4 | (3 << 8), aux1=1, dxL=0, dxR=0, xL=50, y=40), PO(aux0=1 | (5 << 8), aux1=2),
                 PN(), PN(aux0=4 | (3 << 8), aux1=1, dxL=0, dxR=0, xL=50, y=40), PN(aux0=4 | (3 << 8), aux1=2 | (2 << 8), dy=5, steps=6)]),
          [0] * 6)
    check("the walk's 5s: kind 1, kind 2, h1 not 0, opt bit 5, layer old opt bit 4, layer old opt bit 6, model 3, aux1 bit 2,"
          " layer old without OWN, layer new without OWN, an in-place track over a level backdrop",
          plays([PO(kind=1), PO(kind=2), PO(h1=1), PO(opt=0x20), PO(opt=0x10), PO(opt=0x40), PO(aux1=3), PO(aux1=4),
                 prog2(track([seg2(PIECES, 4, kind=0, src=3, dxL=10, lvl0=15, lvl1=15, w1=4096, aux0=0x0101)], NONE, A)),
                 prog2(track([seg2(PIECES, 4, kind=SRC_NEW, dxL=10, lvl0=15, lvl1=15, w1=4096, aux0=0x0101)], 2, A)),
                 prog2(track([seg2(PIECES, 4, kind=0, src=3, dxL=10, lvl0=15, lvl1=15, w1=4096, aux0=0x0101)], 5, A), flags=OWN)]),
          [5] * 11)
    TF = table(1024, 3000, 2000, 4096)                   # falls at j = 3
    T3 = table(2048, 4096)                               # n 2: for steps 5 with stagger 3
    check("an in-place track of two non-WAIT segments, the second (a FILL) with a falling table: 5 at the walk, before the"
          " one-segment shape's 12 (§7.2 as decided: every non-WAIT segment's ease)",
          plays([prog2(track([seg2(SHRINK, 4, src=0, lvl0=15, lvl1=15, h0=40, h1=10), seg2(FILL, 4, kind=3, ease=2, table=100)],
                             NONE, A), flags=OWN)], extra=[m19(100, TF)]), [5])
    check("a falling ease table on an in-place track 5; a staggered layer new's table read at n = steps - stagger (n 2 with"
          " steps 5, stagger 3: taken; with stagger 2: 5); stagger >= steps with a table of its own n: 12 at the values",
          plays([PO(ease=2, table=100)], extra=[m19(100, TF)]) + plays([PN(aux1=2 | (3 << 8), dy=5, steps=5, ease=2, table=100),
                 PN(aux1=2 | (2 << 8), dy=5, steps=5, ease=2, table=100), PN(aux1=2 | (5 << 8), dy=5, steps=5, ease=2, table=100)],
                 extra=[m19(100, T3)]), [5, 0, 5, 12])
    check("the values' 12s: gw 0, gw 65, a 17 x 16 grid (272 pieces), uniform with aux0 not 0x0101, radial with a dx, stagger on"
          " layer old, stagger = steps, layer new src 1, layer old src 0x12 (16 is the vacate's `new` on a bit-14 build, AF1),"
          " layer old f0 not 0, layer old radial f1 < 0, layer old"
          " random gw 2, layer old random dy, an eased level 16",
          plays([PO(aux0=0 | (1 << 8)), PO(aux0=65 | (1 << 8), aux1=2), PO(aux0=17 | (16 << 8), aux1=1, dxL=0, dxR=0),
                 PO(aux0=0x0201), PO(aux0=4 | (3 << 8), aux1=1), PO(aux1=0 | (1 << 8)), PN(aux1=2 | (4 << 8), dy=5, steps=4),
                 PN(src=1), PO(src=0x12), PO(w0=5), PO(aux0=4 | (3 << 8), aux1=1, dxL=0, dxR=0, w1=0xFFFF), PO(aux0=2 | (3 << 8), aux1=2),
                 PO(aux0=1 | (3 << 8), aux1=2, dy=4), PO(lvl1=16)]), [12] * 14)
    print("-- C3 F3: SHRINK's refusals (§7.2, §7.5)")
    check("taken: rows, columns, both, unscaled; every anchor pair",
          plays([SH(), SH(h0=0, h1=0, w0=60, w1=0), SH(w0=50, w1=20), SH(h0=0, h1=0)] +
                [SH(anchor=a) for a in (0, 1, 2, 4, 5, 6, 8, 9, 10)]), [0] * 13)
    check("the walk's 5s: kind 1, opt 4 (bits 0 and 1 are the carry and the row profile on a bit-15 build, AF1), an x, a dy,"
          " aux0, aux1, a vertical anchor 3, a horizontal anchor 3, anchor bit 4, without"
          " OWN; the values' 12s: w1 > w0, w0 > the area's width, h0 > its height, h0 0 with h1 not, the vacate 0x12 (16 is `new`"
          " on a bit-14 build, AF1), an eased level past 15 (lvl1 16; §7.2 as decided: SHRINK's levels feed G)",
          plays([SH(kind=1), SH(opt=4), SH(xL=1), SH(dy=1), SH(aux0=1), SH(aux1=1), SH(anchor=3), SH(anchor=12), SH(anchor=16),
                 prog2(track([seg2(SHRINK, 4, src=0, lvl0=15, lvl1=15, h0=40, h1=10)], NONE, A)),
                 SH(w0=10, w1=20), SH(w0=61, w1=0), SH(h0=41), SH(h0=0, h1=5), SH(src=0x12), SH(lvl1=16)]), [5] * 10 + [12] * 6)
    print("-- C3 F3: the in-place track's rules (§7.2, 12)")
    S1 = seg2(SHRINK, 4, src=0, lvl0=15, lvl1=15, h0=40, h1=10)
    S0 = seg2(SHRINK, 4, src=0, lvl0=15, lvl1=9)        # unscaled: a dim, it moves no pixels
    F = lambda a: track([seg2(FILL, 4, kind=9)], 2, a)
    check("two non-WAIT segments 12; WAITs around one taken; not the first track 12; two in-place tracks 12; a later track"
          " meeting a moving in-place track 12; a later track apart from it taken; a later track over a still one (a dim,"
          " PIECES with f1 0) taken",
          plays([prog2(track([S1, S1], NONE, A), flags=OWN),
                 prog2(track([seg2(WAIT, 2), S1, seg2(WAIT, 2)], NONE, A), flags=OWN),
                 prog2(F((0, 0, 10, 10)), track([S1], NONE, A), flags=OWN),
                 prog2(track([S1], NONE, A), track([S0], NONE, (200, 200, 20, 20)), flags=OWN),
                 prog2(track([S1], NONE, A), F((50, 40, 10, 10)), flags=OWN),
                 prog2(track([S1], NONE, A), F((300, 300, 10, 10)), flags=OWN),
                 prog2(track([S0], NONE, A), F((50, 40, 10, 10)), flags=OWN),
                 prog2(track([seg2(PIECES, 4, kind=0, src=3, dxL=10, lvl0=15, lvl1=15, w1=0, aux0=0x0101)], NONE, A),
                       F((50, 40, 10, 10)), flags=OWN)]),
          [12, 0, 12, 12, 12, 0, 0, 0])
    print("-- C3 F3: in place only in an OWN program, at a SET, a fire, a COMMIT (§7.2: 5)")
    barm = lease + ["settings " + control(OP_FLAGS_SET, ALL | FLAG_BIND).hex(), "msg " + kf]
    NOWN = prog2(track([S1], NONE, A))
    lines = run(barm + [m19(16, NOWN), M(bset(0, ANY, UP, 0, 1, 0)), "dmg"])
    set_r = (rcs(lines)[-1], dmg(lines)["refReason"])
    PL = prog2(F(A))
    lines = run(barm + [m19(16, PL), M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1)), m19(16, NOWN), "tick 2000",
                        "input 4 4 0"])
    fire_r = [l.split()[3] for l in asends(lines) if l.split()[3][8:12] == "9a07"]
    lines = run(barm + [M(blst(0, count=8, shift=0, mark=1)), m19(64, NOWN), M(commit_msg(0, 1, 0, 0, prog4=64)), "dmg"])
    commit_r = (rcs(lines)[-1], dmg(lines)["refReason"])
    check("SHRINK without OWN: a SET 5, a fire 5 (outcome 2), a COMMIT 5",
          (set_r, fire_r, commit_r), ((-1, 5), [applied(1, RING, UP, 2000, reason=5, outcome=2).split()[3]], (-1, 5)))

def pieces_new_model(shadow, area, back, t, steps, gw, gh, model, x, y, dx, dy, f0, f1, seed, stagger, ease, tab, lvl, opt):
    """§7.4's layer new at local step t: over the backdrop level, pieces in index order"""
    l, tt, w, h = area
    xs = [l + (i * w) // gw for i in range(gw + 1)]; ys = [tt + (j * h) // gh for j in range(gh + 1)]
    lut = [(i * lvl) // 15 for i in range(16)]
    out = {(qx, qy): back for qy in range(tt, tt + h) for qx in range(l, l + w)}
    for j in range(gh):
        for i in range(gw):
            pidx = j * gw + i
            if stagger:
                n2 = steps - stagger; d = H3(seed, pidx, 1) % (stagger + 1)
                tp = min(max(t - d, 0), n2); e = _E(ease, n2, tp, tab)
            else:
                e = _E(ease, steps, t, tab)
            f = f0 + _mul12(f1 - f0, e)
            if model == 0: Dx, Dy = _mul12(dx, f), _mul12(dy, f)
            elif model == 1:
                cx, cy = (xs[i] + xs[i + 1]) >> 1, (ys[j] + ys[j + 1]) >> 1; Dx, Dy = _mul12(cx - x, f), _mul12(cy - y, f)
            else:
                r = H3(seed, pidx, t if opt & 0x40 else 0); rx, ry = _s16(r & 0xFFFF), _s16(r >> 16)
                Dx, Dy = _mul(rx, _mul12(dx, f)) >> 15, _mul(ry, _mul12(dy, f)) >> 15
            for qy in range(max(ys[j] + Dy, tt), min(ys[j + 1] + Dy, tt + h)):
                for qx in range(max(xs[i] + Dx, l), min(xs[i + 1] + Dx, l + w)):
                    v = shadow[(qx - Dx, qy - Dy)]
                    if opt & 0x10 and v == 0: continue
                    out[(qx, qy)] = lut[v]
    return out

def f3_wide_checks(check, kf):
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    LV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15]
    paint = "msg " + batch_hex(bytes([21]) + rect(0, 0, 640, 480) + bytes([2]),
                               *[bytes([21]) + rect(30 + 5 * i + (i % 3), 20 + (i * 7) % 40, 1 + i % 4, 200) + bytes([LV[i % 14]]) for i in range(60)],
                               *[bytes([21]) + rect(20, 30 + 9 * r, 400, 1 + r % 3) + bytes([(r * 5) % 16]) for r in range(20)])
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, paint]
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def grid(hexs, area):
        l, t, w, h = area
        return {(l + c, t + r): int(hexs[r * w + c], 16) for r in range(h) for c in range(w)}
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    print("-- C3 F3: PIECES layer new against §7.4's function (uniform, radial, random; stagger; reseed; transparency)")
    A = (51, 36, 47, 33)
    for what, kw in (("uniform, f0 4096 -> f1 0 (assembling)", dict(model=0, gw=1, gh=1, dx=-23, dy=11, f0=4096, f1=0)),
                     ("radial 6x4, f0 0 -> f1 5000, ramp 15 -> 6", dict(model=1, gw=6, gh=4, x=70, y=50, f0=0, f1=5000, lvl1=6)),
                     ("random 5x5, stagger 3, transparent", dict(model=2, gw=5, gh=5, dx=30, dy=-20, f0=4096, f1=0, stagger=3, opt=0x10, seed=9)),
                     ("random 4x2, reseed every step, the tag mixed", dict(model=2, gw=4, gh=2, dx=25, dy=9, f0=0, f1=4096, opt=0xC0, seed=5)),
                     ("random 4x3, stagger 3, an uploaded table of n' = 3, ramp 4 -> 15 (the level read at min(t, n'))",
                      dict(model=2, gw=4, gh=3, dx=17, dy=-9, f0=4096, f1=0, stagger=3, seed=3, ease=2, tab=[1000, 3000, 4096], lvl0=4))):
        n = 6
        seg = seg2(PIECES, n, kind=SRC_NEW, xL=kw.get("x", 0), xR=kw.get("x", 0), y=kw.get("y", 0), dxL=kw.get("dx", 0),
                   dxR=kw.get("dx", 0), dy=kw.get("dy", 0), lvl0=kw.get("lvl0", 15), lvl1=kw.get("lvl1", 15), h0=kw.get("seed", 0),
                   w0=kw["f0"] & 0xFFFF, w1=kw["f1"] & 0xFFFF, aux0=kw["gw"] | (kw["gh"] << 8),
                   aux1=kw["model"] | (kw.get("stagger", 0) << 8), opt=kw.get("opt", 0), ease=kw.get("ease", 0),
                   table=300 if kw.get("tab") else 0)
        pr = prog2(track([seg], 4, A), flags=OWN)
        rd = "fpx %d %d %d %d" % A
        cmds = arm + ([m19(300, table(*kw["tab"]))] if kw.get("tab") else []) + ["px %d %d %d %d" % A, m19(16, pr), "tick 1000", play(0, tag=0x1234), rd] + \
               [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)]
        lines = run(cmds)
        sh = grid(val(lines, "px")[0][0], A)
        seed = kw.get("seed", 0) ^ (0x1234 if kw.get("opt", 0) & 0x80 else 0)
        want = [flat(pieces_new_model(sh, A, 4, k, n, kw["gw"], kw["gh"], kw["model"], kw.get("x", 0), kw.get("y", 0), kw.get("dx", 0),
                                      kw.get("dy", 0), kw["f0"], kw["f1"], seed, kw.get("stagger", 0), kw.get("ease", 0), kw.get("tab"),
                                      kw.get("lvl0", 15) + _mul12(kw.get("lvl1", 15) - kw.get("lvl0", 15), _E(kw.get("ease", 0), n, k, kw.get("tab"))),
                                      kw.get("opt", 0)), A) for k in range(1, n + 1)]
        check(f"PIECES layer new, {what}: steps 1..{n} equal the text's function", [x[0] for x in val(lines, "fpx")], want)

    print("-- C3 F3: random in-place programs under random schedules against the text's function (folds included)")
    rnd = random.Random(1119)
    runs = same = taken = 0
    for n_prog in range(70):
        l, t = rnd.randint(0, 560), rnd.randint(0, 420)
        area = (l, t, rnd.randint(8, min(48, 640 - l)), rnd.randint(6, min(36, 480 - t)))
        pre, n, post = rnd.randint(0, 2), rnd.randint(2, 7), rnd.randint(0, 1)
        ease = rnd.choice((0, 1, 2))
        tab = None
        if ease == 2:
            pts = sorted(rnd.randint(0, 4096) for _ in range(n - 1)); tab = pts + [4096]
        lvl0, lvl1 = rnd.randint(4, 15), rnd.randint(0, 15)
        vac = rnd.randint(0, 15)
        if rnd.random() < 0.55:
            model = rnd.choice((0, 1, 2))
            gw, gh = (1, 1) if model == 0 else (1, rnd.randint(1, 12)) if model == 2 else (rnd.randint(1, 8), rnd.randint(1, 8))
            x, y = area[0] + rnd.randint(-10, area[2] + 10), area[1] + rnd.randint(-10, area[3] + 10)
            dx = rnd.randint(-40, 40) if model != 1 else 0
            dy = rnd.randint(-30, 30) if model == 0 else 0
            f1 = rnd.randint(0, 6000)
            seed = rnd.randint(0, 0xFFFF)
            seg = seg2(PIECES, n, ease=ease, table=200 if tab else 0, kind=0, src=vac, xL=x, xR=x, y=y, dxL=dx, dxR=dx, dy=dy,
                       lvl0=lvl0, lvl1=lvl1, h0=seed, w1=f1, aux0=gw | (gh << 8), aux1=model)
            model_f = lambda base, b, k, mv: pieces_old_model(base, area, mv, b, k, gw, gh, model, vac, x, y, dx, dy, f1, seed)
        else:
            Wa, Ha = area[2], area[3]
            w0 = rnd.choice((0, Wa, rnd.randint(1, Wa))); w1 = rnd.randint(0, w0) if w0 else 0
            h0 = rnd.choice((0, Ha, rnd.randint(1, Ha))); h1 = rnd.randint(0, h0) if h0 else 0
            anchor = rnd.choice((0, 1, 2)) | (rnd.choice((0, 1, 2)) << 2)
            seg = seg2(SHRINK, n, ease=ease, table=200 if tab else 0, src=vac, lvl0=lvl0, lvl1=lvl1, w0=w0, w1=w1, h0=h0, h1=h1, anchor=anchor)
            model_f = lambda base, b, k, mv: shrink_model(base, area, mv, b, k, w0, w1, h0, h1, anchor, vac)
        segs = [seg2(WAIT, 1)] * pre + [seg] + [seg2(WAIT, 1)] * post
        T = pre + n + post
        pr = prog2(track(segs, NONE, area), flags=OWN)
        mv = Mover(pre, n, ease, tab, lvl0, lvl1)
        ticks = [1000 + 34 * j for j in range(1, T)]
        for trial in range(3):
            sub = ticks if trial == 0 else sorted(rnd.sample(ticks, rnd.randint(0, len(ticks))))
            rd = "fpx %d %d %d %d" % area
            cmds = arm + ([m19(200, table(*tab))] if tab else []) + [rd, m19(16, pr), "tick 1000", play(0), rd]
            for tk in sub: cmds += [f"tick {tk}", "wake", rd]
            cmds += [f"tick {1000 + 34 * T}", "wake", rd]
            lines = run(cmds)
            runs += 1
            if rcs(lines)[-1] != 0: continue
            taken += 1
            pics = [x[0] for x in val(lines, "fpx")]
            base, d, ok = grid(pics[0], area), 0, True
            for i, tk in enumerate([1000] + sub + [1000 + 34 * T]):
                k = min(T, 1 + (tk - 1000) // 34)
                if k > d:
                    base = model_f(base, d, k, mv); d = k
                if flat(base, area) != pics[i + 1]: ok = False
            same += ok
    print(f"  note  {runs} schedule runs of 70 random programs, {taken} taken")
    check("every taken run equals the text's function at every present, whatever steps its schedule folds", same, taken)

# ---- C3 F4 (Damage FIRMWARE.md §7.6, §7.2): GLYPHS — a model of the schedule and of the rain written from the text, the
# fold invariant for rain in place, the walk's refusals ----
def _glyph(w, h, pix): return bytes([w, h]) + rle1(pix)
def _font(entries):
    """224 off4 entries, code c at c - 32; `entries` maps code -> off4 (others 0)"""
    return b"".join(struct.pack("<H", entries.get(c, 0)) for c in range(32, 256))
def _alpha(codes):
    b = bytes([len(codes)] + list(codes))
    return b + bytes((-len(b)) % 4)
def _cells(cells, alpha4, noise, z=(0, 0, 0)):
    return struct.pack("<HHB", len(cells), alpha4, noise) + bytes(z) + b"".join(
        struct.pack("<hhBBHBBBB", bx, by, bw, bh, f4, old, new, fill, opt) for bx, by, bw, bh, f4, old, new, fill, opt in cells)
def _rain(cols, trail, cw, ch, f4, a4, head, tail, reveal, fill, spread, flicker, z=0):
    return struct.pack("<BBBBHHBBBBBBH", cols, trail, cw, ch, f4, a4, head, tail, reveal, fill, spread, flicker, z)

GLYPHS_DEF = {65: (5, 7), 66: (4, 6), 67: (6, 5), 68: (3, 8), 69: (7, 7), 70: (5, 5)}
def glyph_pixels(code):
    w, h = GLYPHS_DEF[code]
    return [((x * 3 + y * 5 + code) % 16) if (x + y + code) % 4 else 0 for y in range(h) for x in range(w)]

def glyphs_setup():
    """the cache: glyph records at byte 8192.., the font at 4096 (code 32's entry outside the cache: never read), alphabet A
    (65..70) at 5120, alphabet B (65, 32, 67, 70) at 5184; returns (writes, font off4, alphabet A off4, alphabet B off4)"""
    writes, ent, at = [], {32: 0xFFFF}, 8192
    for code in GLYPHS_DEF:
        w, h = GLYPHS_DEF[code]
        rec = _glyph(w, h, glyph_pixels(code))
        writes.append(m19(at // 4, rec)); ent[code] = at // 4
        at += (len(rec) + 3) & ~3
    writes += [m19(4096 // 4, _font(ent)), m19(5120 // 4, _alpha([65, 66, 67, 68, 69, 70])), m19(5184 // 4, _alpha([65, 32, 67, 70]))]
    return writes, 4096 // 4, 5120 // 4, 5184 // 4

def cells_model(base, area, cells, alpha, noise, n, seed, t, lvl, X=0, Y=0):
    """§7.6's CELLS at local step t over `base` (dict); X, Y the eased offsets"""
    l, tt, w, h = area
    out = dict(base)
    for c, (bx, by, bw, bh, f4, old, new, fill, opt) in enumerate(cells):
        bx, by = bx + X, by + Y
        sc = 1 + H2(seed, c) % (n - noise)
        code = old if t < sc else alpha[H3(seed, c, t) % len(alpha)] if t < sc + noise else new
        if fill != 0xFF and not (t >= sc + noise and new != 0):
            for y in range(max(by, tt), min(by + bh, tt + h)):
                for x in range(max(bx, l), min(bx + bw, l + w)): out[(x, y)] = fill
        if code in (0, 32): continue
        top = opt & 15; lut = [((15 - i if opt & 0x20 else i) * ((top * lvl) // 15)) // 15 for i in range(16)]
        gw, gh = GLYPHS_DEF[code]
        for i, v in enumerate(glyph_pixels(code)):
            x, y = bx + i % gw, by + i // gw
            if v and l <= x < l + w and tt <= y < tt + h: out[(x, y)] = lut[v]
    return out

def rain_model(base, shadow, area, rec, alpha, seed, t, e, lvl, X=0, Y=0):
    cols, trail, cw, ch, headL, tailL, reveal, fill, spread, flicker = rec
    l, tt, w, h = area
    R = -(-h // ch)
    out = dict(base)
    def box(x0, y0, x1, y1):
        return [(x, y) for y in range(max(y0, tt), min(y1, tt + h)) for x in range(max(x0, l), min(x1, l + w))]
    for c in range(cols):
        xc = l + X + c * cw; oc = H2(seed, c) % (spread + 1)
        head = -oc + (_s32((R + oc + trail) * e) >> 12)
        for r in range(R):
            yr = tt + Y + r * ch
            cell = box(xc, yr, xc + cw, yr + ch)
            if r > head: continue
            if r <= head - trail:
                for q in cell: out[q] = shadow[q] if reveal == 1 else fill if reveal == 2 else out[q]
                continue
            u = head - r
            Lu = headL if trail == 1 else (headL * (trail - 1 - u) + tailL * u) // (trail - 1)
            for q in cell: out[q] = fill
            code = alpha[H3(seed, c, r * 256 + t // flicker) % len(alpha)]
            if code == 32: continue
            lut = [(i * ((Lu * lvl) // 15)) // 15 for i in range(16)]
            gw, gh = GLYPHS_DEF[code]
            cs = set(cell)
            for i, v in enumerate(glyph_pixels(code)):
                q = (xc + i % gw, yr + i // gw)
                if v and q in cs: out[q] = lut[v]
    return out

def f4_checks(check, kf):
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    LV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15]
    paint = "msg " + batch_hex(bytes([21]) + rect(0, 0, 640, 480) + bytes([2]),
                               *[bytes([21]) + rect(30 + 5 * i + (i % 3), 20 + (i * 7) % 40, 1 + i % 4, 200) + bytes([LV[i % 14]]) for i in range(60)])
    writes, F4, AA, AB = glyphs_setup()
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, paint] + writes
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def grid(hexs, area):
        l, t, w, h = area
        return {(l + c, t + r): int(hexs[r * w + c], 16) for r in range(h) for c in range(w)}
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    A = (40, 40, 96, 48)
    rnd = random.Random(4)
    cells = []
    for c in range(14):
        cells.append((A[0] + (c % 7) * 13 - 3, A[1] + (c // 7) * 20 + 2, 9, 10, F4, rnd.choice((0, 32, 65, 66, 67)),
                      rnd.choice((0, 32, 68, 69, 70)), rnd.choice((0xFF, 1, 7, 12)), rnd.choice((15, 9, 0x2F, 0x28))))
    print("-- C3 F4: CELLS against §7.6's schedule (codes 0 and 32 by phase only, the fill by phase, the LUT, transparency)")
    n, noise, seed = 7, 2, 0x3333
    CT = struct.pack("<HHH", 1, 0, 6000 // 4) + bytes(2)                         # a cell table of one list, at byte 5888
    LST = _cells(cells, AA, noise)
    pr = prog2(track([seg2(GLYPHS, n, kind=0, src=5888 // 4, h0=seed, lvl0=15, lvl1=10, aux0=0)], 3, A))
    rd = "fpx %d %d %d %d" % A
    lines = run(arm + [m19(5888 // 4, CT), m19(6000 // 4, LST), "glyphwalks", m19(16, pr), "tick 1000", play(0), "glyphwalks", rd] +
                [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)])
    base = {(A[0] + c, A[1] + r): 3 for r in range(A[3]) for c in range(A[2])}
    want = [flat(cells_model(base, A, cells, [65, 66, 67, 68, 69, 70], noise, n, seed, k, 15 + _mul12(10 - 15, _E(0, n, k))), A)
            for k in range(1, n + 1)]
    check("CELLS: 14 cells over a level backdrop, steps 1..7 equal the text's schedule (noise 2, the level 15 -> 10)",
          (rcs(lines)[-1], [x[0] for x in val(lines, "fpx")] == want), (0, True))
    print("  note  CELLS: distinct pictures over the 7 steps %d; pixels not the backdrop at each step %s" % (
          len(set(want)), [sum(ch != "3" for ch in w) for w in want]))
    check("each (font, code) pair walked once a message: 6 codes of one font (the alphabet's six; cells' 0 and 32 name none)",
          [int(x[0]) for x in val(lines, "glyphwalks")][1], 6)
    for what, n, noise, back, flags in (("n = N + 1 (n 4, N 3: every cell's s_c is 1)", 4, 3, 3, 0),
                                        ("over the backdrop `new` in an OWN program (settled cells draw no box)", 6, 1, BNEW, OWN)):
        pr = prog2(track([seg2(GLYPHS, n, kind=0, src=5888 // 4, h0=0x77, lvl0=15, lvl1=15)], back, A), flags=flags)
        rd = "fpx %d %d %d %d" % A
        lines = run(arm + [m19(5888 // 4, CT), m19(6000 // 4, _cells(cells, AA, noise)), "px %d %d %d %d" % A, m19(16, pr), "tick 1000",
                           play(0), rd] + [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)])
        sh = grid(val(lines, "px")[0][0], A)
        base = sh if back == BNEW else {(A[0] + c, A[1] + r): back for r in range(A[3]) for c in range(A[2])}
        want = [flat(cells_model(base, A, cells, [65, 66, 67, 68, 69, 70], noise, n, 0x77, k, 15), A) for k in range(1, n + 1)]
        check(f"CELLS {what}: steps 1..{n} equal the text's schedule", (rcs(lines)[-1], [x[0] for x in val(lines, "fpx")] == want),
              (0, True))

    print("-- C3 F4: RAIN against §7.6's heads, lit cells, trail levels, flicker; reveal 0, and in place 1 and 2")
    B = (60, 50, 80, 60)
    for reveal, (cw, ch) in ((0, (10, 12)), (1, (10, 12)), (2, (10, 12)), (0, (4, 5)), (1, (4, 5)), (2, (3, 4))):
        n, seed = 8, 0x5150
        rec = (8, 3, cw, ch, 15, 4, reveal, 1, 3, 2)
        RR = _rain(8, 3, cw, ch, F4, AB, 15, 4, reveal, 1, 3, 2)
        back, flags = (2, 0) if reveal == 0 else (NONE, OWN)
        pr = prog2(track([seg2(GLYPHS, n, kind=1, src=5888 // 4, h0=seed, lvl0=15, lvl1=15)], back, B), flags=flags)
        rd = "fpx %d %d %d %d" % B
        # after step 1 a phone frame paints stripes over the area: held in an owner's rect (the panel keeps step 1), in the
        # shadow — reveal 1 then copies the new shadow's cells above the trail (§7.3's `new` read from the live shadow)
        frame = "msg " + batch_hex(*[bytes([21]) + rect(B[0] + 3 + 9 * i, B[1], 4, B[3]) + bytes([13 - i]) for i in range(8)])
        lines = run(arm + [m19(5888 // 4, RR), rd, "px %d %d %d %d" % B, m19(16, pr), "tick 1000", play(0), rd, frame,
                           "px %d %d %d %d" % B] + [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)])
        pics = [x[0] for x in val(lines, "fpx")]
        shadows = [grid(x[0], B) for x in val(lines, "px")]
        base = grid(pics[0], B) if reveal else {(B[0] + c, B[1] + r): 2 for r in range(B[3]) for c in range(B[2])}
        want = []
        for k in range(1, n + 1):
            out = rain_model(base, shadows[0 if k == 1 else 1], B, rec, [65, 32, 67, 70], seed, k, _E(0, n, k), 15)
            want.append(flat(out, B))
            if reveal: base = out
            else: base = {(B[0] + c, B[1] + r): 2 for r in range(B[3]) for c in range(B[2])}
        check(f"RAIN reveal {reveal}: steps 1..{n} equal the text's function (8 columns, trail 3, {cw} x {ch} cells, spread 3,"
              " flicker 2; a glyph clipped to its cell)", (rcs(lines)[-1], pics[1:] == want), (0, True))
        print("  note  reveal %d: pixels changed from the first picture at steps 1..%d: %s; distinct pictures %d; the new"
              " shadow's pixels on the panel at T %d" % (reveal, n, [sum(a != b for a, b in zip(pics[0], q)) for q in pics[1:]],
              len(set(pics[1:])), sum(grid(pics[-1], B)[q] == v != shadows[0][q] for q, v in shadows[1].items())))

    print("-- C3 F4: the fold invariant for rain in place (still offsets, glyphs inside cells, §7.2)")
    alike = []
    for reveal in (1, 2):
        for spread, trail, cw, ch in ((0, 1, 10, 12), (5, 4, 10, 12), (12, 9, 10, 12), (3, 2, 4, 5), (7, 5, 3, 4)):
            n = 9
            RR = _rain(8, trail, cw, ch, F4, AB, 15, 3, reveal, 6, spread, 3)
            pr = prog2(track([seg2(GLYPHS, n, kind=1, src=5888 // 4, h0=77, lvl0=15, lvl1=11, ease=1)], NONE, B),
                       track([seg2(FILL, n, kind=0)], NONE, (B[0] + 4, B[1] + 4, 6, 6)), flags=OWN)
            ticks = [1000 + 34 * j for j in range(1, n)]
            def sched(sub):
                cmds = arm + [m19(5888 // 4, RR), m19(16, pr), "tick 1000", play(0), "crc"]
                for tk in sub: cmds += [f"tick {tk}", "wake", "crc"]
                return [l.split()[2] for l in run(cmds) if l.startswith("crc ")]
            full = sched(ticks)
            ok = True
            for trial in range(5):
                sub = sorted(rnd.sample(ticks[:-1], rnd.randint(0, n - 2))) + [ticks[-1]]
                got = sched(sub)
                ks = lambda tk: min(n, 1 + (tk - 1000) // 34)
                for i, tk in enumerate(sub): ok &= len(got) == len(sub) + 1 and got[i + 1] == full[ks(tk) - 1]   # full[k - 1]: step k
            alike.append(ok)
    check("rain in place (reveal 1 and 2; spread 0..12, trail 1..9, cells 10 x 12 and smaller than the glyphs, 4 x 5 and"
          " 3 x 4, the columns short of the area; a later FILL repainted every step): 5 random schedules each equal the"
          " every-step schedule at every common step and at T", alike, [True] * 10)

    print("-- C3 F4: the walk's and the values' refusals (§7.2, §7.6)")
    def plays(progs, extra=()):
        cmds = list(arm) + list(extra)
        for pr in progs: cmds += [close(0xFF), m19(16, pr), play(0), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-3 * len(progs) + 2::3]
        return [x["refReason"] if rc else 0 for rc, x in zip(r, d)]
    CEL = lambda steps=7, **kw: prog2(track([seg2(GLYPHS, steps, **{**dict(kind=0, src=5888 // 4, lvl0=15, lvl1=15), **kw})], 3, A))
    def tbl(n=1, z=0, off=6000): return m19(5888 // 4, struct.pack("<HHH", n, z, off // 4) + bytes(2))
    good = [tbl(), m19(6000 // 4, _cells(cells[:3], AA, 2))]
    one = lambda c: m19(6000 // 4, _cells([c], AA, 1))
    C0 = (A[0], A[1], 9, 10, F4, 65, 66, 1, 15)
    padded = m19(5888 // 4, struct.pack("<HHHH", 1, 0, 6000 // 4, 6000 // 4))   # n 1; the padding names the list too
    check("the index at n is 5 though the table's padding (not read) names a good list; an alphabet code 0 is 5 (an"
          " alphabet's codes are 32..255)", [plays([CEL(aux0=1)], [padded] + good[1:])[0], plays([CEL(aux0=0)], [padded] + good[1:])[0],
           plays([CEL()], [good[0], m19(6000 // 4, _cells([C0], 6400 // 4, 1)), m19(6400 // 4, _alpha([65, 0]))])[0]], [5, 0, 5])
    check("CELLS taken; the walk's 5s: a table n 0, n 1025, its reserved u16, the index past n, a list count 0, its reserved"
          " bytes, an alphabet n 0, an alphabet code 31, a cell's old 31, a fill 16, a cell opt bit 4, a font outside the cache",
          [plays([CEL()], good)[0], plays([CEL()], [tbl(n=0)] + good[1:])[0], plays([CEL()], [tbl(n=1025)] + good[1:])[0],
           plays([CEL()], [tbl(z=1)] + good[1:])[0], plays([CEL(aux0=1)], good)[0],
           plays([CEL()], [good[0], m19(6000 // 4, struct.pack("<HHB", 0, AA, 1) + bytes(3))])[0],
           plays([CEL()], [good[0], m19(6000 // 4, _cells([C0], AA, 1, z=(0, 1, 0)))])[0],
           plays([CEL()], [good[0], m19(6000 // 4, _cells([C0], 6400 // 4, 1)), m19(6400 // 4, bytes([0, 0, 0, 0]))])[0],
           plays([CEL()], [good[0], m19(6000 // 4, _cells([C0], 6400 // 4, 1)), m19(6400 // 4, _alpha([65, 31]))])[0],
           plays([CEL()], [good[0], one(C0[:5] + (31,) + C0[6:])])[0], plays([CEL()], [good[0], one(C0[:7] + (16, 15))])[0],
           plays([CEL()], [good[0], one(C0[:8] + (0x1F,))])[0], plays([CEL()], [good[0], one(C0[:4] + (0x3FFF,) + C0[5:])])[0]],
          [0] + [5] * 12)
    check("the values' 12: the noise past the steps (N 5, n 2: n - N below 1 without reaching 0)",
          plays([CEL(steps=2)], [tbl(), m19(6000 // 4, _cells(cells[:3], AA, 5))]), [12])
    check("the values' 12s: the noise at the steps (n - N = 0), an eased level 16; the field rules' 5s: kind 2, h1, w0, aux1,"
          " opt bit 6", plays([CEL(steps=2), CEL(lvl1=16), CEL(kind=2), CEL(h1=1), CEL(w0=1), CEL(aux1=1), CEL(opt=0x40)],
                            [tbl(), m19(6000 // 4, _cells(cells[:3], AA, 2))]), [12, 12, 5, 5, 5, 5, 5])
    RN = lambda back=2, flags=0, **kw: prog2(track([seg2(GLYPHS, 8, **{**dict(kind=1, src=5888 // 4, lvl0=15, lvl1=15), **kw})],
                                                back, B), flags=flags)
    rr = lambda **kw: m19(5888 // 4, _rain(**{**dict(cols=8, trail=3, cw=10, ch=12, f4=F4, a4=AB, head=15, tail=4, reveal=0, fill=1,
                                                       spread=3, flicker=2), **kw}))
    check("RAIN taken; the walk's 5s: cols 0, cols 129, trail 0, trail 33, cw 0, ch 0, headLvl 16, reveal 3, flicker 0, the"
          " reserved u16, a RAIN aux0; reveal 1 and reveal 2 outside OWN; in place over a level backdrop",
          [plays([RN()], [rr()])[0]] + [plays([RN()], [rr(**kw)])[0] for kw in
           (dict(cols=0), dict(cols=129), dict(trail=0), dict(trail=33), dict(cw=0), dict(ch=0), dict(head=16), dict(reveal=3),
            dict(flicker=0), dict(z=1))] + [plays([RN(aux0=1)], [rr()])[0], plays([RN(back=NONE)], [rr(reveal=1)])[0],
           plays([RN()], [rr(reveal=2)])[0], plays([RN(back=2, flags=OWN)], [rr(reveal=2)])[0]], [0] + [5] * 14)
    W2 = seg2(WAIT, 2)
    G2 = lambda: seg2(GLYPHS, 8, kind=1, src=5888 // 4, lvl0=15, lvl1=15)
    check("rain in place keeps §7.2's in-place track rules: a second non-WAIT segment 12, not the first track 12, a second"
          " in-place track 12; WAITs around one rain segment, and a later track over it (rain moves no pixels): taken",
          [plays([prog2(track([G2(), seg2(FILL, 2, kind=3)], NONE, B), flags=OWN)], [rr(reveal=2)])[0],
           plays([prog2(track([seg2(FILL, 2, kind=3)], 3, (300, 300, 8, 8)), track([G2()], NONE, B), flags=OWN)], [rr(reveal=2)])[0],
           plays([prog2(track([G2()], NONE, B), track([G2()], NONE, (B[0], B[1] + 70, 40, 20)), flags=OWN)], [rr(reveal=1)])[0],
           plays([prog2(track([W2, G2(), W2], NONE, B), flags=OWN)], [rr(reveal=1)])[0],
           plays([prog2(track([G2()], NONE, B), track([seg2(FILL, 8, kind=9)], NONE, (B[0] + 4, B[1] + 4, 9, 9)), flags=OWN)], [rr(reveal=2)])[0]],
          [12, 12, 12, 0, 0])
    check("rain in place with moving offsets (a dx, a dy): 12; still: taken",
          [plays([RN(back=NONE, flags=OWN, dxL=4, dxR=4)], [rr(reveal=2)])[0], plays([RN(back=NONE, flags=OWN, dy=3)], [rr(reveal=2)])[0],
           plays([RN(back=NONE, flags=OWN)], [rr(reveal=2)])[0]], [12, 12, 0])

    print("-- C3 F4: codes 0 and 32 name nothing; a write over a glyph closes; a glyph cut short ends inside its cell")
    lines = run(arm + [tbl(), m19(6000 // 4, _cells([(A[0], A[1], 9, 10, F4, 0, 32, 7, 15)], AA, 1)), "glyphwalks", m19(16, CEL(steps=3)),
                       "tick 1000", play(0), "glyphwalks", "tick 1102", "wake", "fpx %d %d 9 10" % A[:2]])
    check("a cell whose codes are 0 and 32 (the font's code-32 entry outside the cache: never read) is taken, walks the"
          " alphabet's six glyphs only, and shows its fill (7) until its new code's phase, then nothing of a glyph",
          (rcs(lines)[-1], [int(x[0]) for x in val(lines, "glyphwalks")][1]), (0, 6))
    ent = {}
    at = 8192
    for code in GLYPHS_DEF:
        ent[code] = at // 4; at += (len(_glyph(*GLYPHS_DEF[code], glyph_pixels(code))) + 3) & ~3
    fonts = [m19((12288 + 448 * i) // 4, _font(ent)) for i in range(10)]
    ten = [(A[0] + 9 * i, A[1], 9, 10, (12288 + 448 * i) // 4, 65, 70, 1, 15) for i in range(10)]
    two = prog2(track([seg2(GLYPHS, 7, kind=0, src=5888 // 4, lvl0=15, lvl1=15)], 3, A),
                track([seg2(GLYPHS, 7, kind=0, src=5888 // 4, lvl0=15, lvl1=15)], 3, (A[0], A[1] + 20, A[2], 20)))
    lines = run(arm + fonts + [tbl(), m19(6000 // 4, _cells(ten, AA, 1)), "glyphwalks", m19(16, CEL()), play(0), "glyphwalks",
                               close(0xFF), m19(16, two), play(0), "glyphwalks"])
    check("ten fonts in one list: each (font, code) walked once a segment (60 = 10 x the alphabet's 6, the cells' codes in it);"
          " two segments of that list in one program: 96 (the first four fonts' pairs once a walk, the fifth slot's again: F5)",
          (rcs(lines)[-1], [int(x[0]) for x in val(lines, "glyphwalks")][1:]), (0, [60, 96]))
    ent2 = dict(ent); ent2[72] = 2496                                   # code 72: a record whose stream runs out
    two_alpha = prog2(track([seg2(GLYPHS, 7, kind=0, src=5888 // 4, lvl0=15, lvl1=15, aux0=0)], 3, A),
                      track([seg2(GLYPHS, 7, kind=0, src=5888 // 4, lvl0=15, lvl1=15, aux0=1)], 3, (A[0], A[1] + 20, A[2], 20)))
    def alpha2(code):
        return run(arm + [m19(2496, bytes([5, 5]) + rle1([1, 1, 1])), m19(4096 // 4, _font(ent2)),
                          m19(5888 // 4, struct.pack("<HHHH", 2, 0, 6000 // 4, 6400 // 4)),
                          m19(6000 // 4, _cells([C0], AA, 1)), m19(6400 // 4, _cells([C0], 6600 // 4, 1)), m19(6600 // 4, _alpha([code])),
                          m19(16, two_alpha), play(0), "dmg"])
    got = [plays_rc for plays_rc in [(dmg([l for l in alpha2(c) if l.startswith("dmg ")])["refReason"]) for c in (72, 66)]]
    check("a second CELLS segment of the same font with another alphabet walks that alphabet's glyphs: code 72's record (its"
          " stream runs out) is 5; with code 66 (walked by the first) taken (F4 walked an alphabet only at a font's first meeting)",
          got, [5, 0])
    bad72 = [m19(2496, bytes([5, 5]) + rle1([1, 1, 1])), m19(4096 // 4, _font(ent2))]
    check("a RAIN record's alphabet with n 0 is 5; one naming code 72 (its record's stream runs out) is 5; a cell whose old or"
          " new code is 72 is 5 (F5's sweep: each answer of these walks read, not only made) — each program also eases a level to"
          " 16, so a walk that took the record shows as the values' 12 and nothing is drawn",
          [plays([RN(lvl1=16)], [rr(a4=6700 // 4), m19(6700 // 4, bytes([0, 0, 0, 0]))])[0],
           plays([RN(lvl1=16)], bad72 + [rr(a4=6700 // 4), m19(6700 // 4, _alpha([65, 72]))])[0],
           plays([CEL(lvl1=16)], bad72 + [tbl(), one(C0[:5] + (72,) + C0[6:])])[0],
           plays([CEL(lvl1=16)], bad72 + [tbl(), one(C0[:6] + (72,) + C0[7:])])[0]],
          [5, 5, 5, 5])
    lines = run(arm + good + [m19(16, CEL()), play(0), "inst 0", retarget(0), "dmg", "inst 0"])
    check("a RETARGET of a bound GLYPHS program is 12 (§7.2's shape rule), the instance as it was",
          (dmg([l for l in lines if l.startswith("dmg ")])["refReason"], len({tuple(l.split()[2:11]) for l in lines if l.startswith("inst ")}) == 1), (12, True))
    lines = run(arm + good + [m19(16, CEL()), "tick 1000", play(0), "inst 0", m19(8192 // 4, _glyph(5, 7, glyph_pixels(65))), "inst 0"])
    st = [int(l.split()[2]) for l in lines if l.startswith("inst ")]
    check("a cache write over one glyph record the instance read closes it (close-on-meet over the read range)", st, [1, 0])
    def cut_run(cut):
        lines = run(arm + [rr(), "fpx 0 0 640 480", f"glyphcut {cut}", m19(16, RN()), "tick 1000", play(0)] +
                    [x for j in range(1, 4) for x in (f"tick {1000 + 34 * j}", "wake")] + ["fpx 0 0 640 480"])
        before, after = [x[0] for x in val(lines, "fpx")]               # after: step 4 of 8 (at T no cell is lit)
        inside = lambda i: B[0] <= i % 640 < B[0] + B[2] and B[1] <= i // 640 < B[1] + B[3]
        return (rcs(lines)[-1], all(before[i] == after[i] for i in range(640 * 480) if not inside(i)),
                sum(after[i] not in "12" for i in range(640 * 480) if inside(i)), after)   # glyph pixels: not the backdrop, not fillLvl
    cuts = [cut_run(c) for c in (0, 1, 3)]
    print("  note  the cut runs (rc, outside unchanged, glyph pixels inside): uncut %s, 1 B %s, 3 B %s" % tuple(c[:3] for c in cuts))
    nog = {(B[0] + c, B[1] + r): 2 for r in range(B[3]) for c in range(B[2])}      # step 4's boxes, no glyph drawn
    nog = rain_model(nog, nog, B, (8, 3, 10, 12, 15, 4, 0, 1, 3, 2), [32], 0, 4, _E(0, 8, 4), 15)
    within = all(cut[3][y * 640 + x] in ("%x" % nog[(x, y)], cuts[0][3][y * 640 + x]) for cut in cuts[1:]
                 for y in range(B[1], B[1] + B[3]) for x in range(B[0], B[0] + B[2]))
    check("a cut glyph's every drawn pixel is one the uncut draw puts at that place (inside its cell): a stream cut short ends"
          " the draw, nothing else changes", within, True)
    check("a glyph whose stream is cut short (a host door: 1 B, 3 B) ends its draw: the run to step 4 draws nothing outside the"
          " area, and fewer glyph pixels the shorter the stream (a 1-B token may hold a run)", (all(c[1] for c in cuts), cuts[0][2] > cuts[2][2] > cuts[1][2]),
          (True, True))

def f4_wide_checks(check, kf):
    """random GLYPHS programs against the text's function at every step, and the fold invariant for random rain in place"""
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    writes, F4, AA, AB = glyphs_setup()
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf] + writes
    ALPHA = {AA: [65, 66, 67, 68, 69, 70], AB: [65, 32, 67, 70]}
    rnd = random.Random(0xF4)
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def grid(hexs, area):
        l, t, w, h = area
        return {(l + c, t + r): int(hexs[r * w + c], 16) for r in range(h) for c in range(w)}
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    def rarea(): return (rnd.randint(0, 500), rnd.randint(0, 380), rnd.randint(8, 120), rnd.randint(8, 90))
    print("-- C3 F4: random CELLS and RAIN programs against §7.6's text at every step (offsets moving, levels eased, tags mixed)")
    bad, runs, cells_n, rain_n = [], 0, 0, 0
    for i in range(72):
        kind = i % 3                                        # 0 CELLS, 1 RAIN reveal 0 moving, 2 RAIN in place (OWN, still)
        A = rarea()
        n = rnd.randint(2, 9); ease = rnd.choice((0, 1)); lvl0, lvl1 = rnd.randint(0, 15), rnd.randint(0, 15)
        mix = rnd.random() < 0.5; h0 = rnd.randint(0, 0xFFFF); seed = h0 ^ (0x1234 if mix else 0)
        x, y = rnd.randint(-12, 12), rnd.randint(-12, 12)
        dx, dy = (rnd.randint(-30, 30), rnd.randint(-30, 30)) if kind != 2 else (0, 0)
        back = rnd.randint(0, 15)
        if kind == 0:
            a4 = rnd.choice((AA, AB))
            cells = [(A[0] + rnd.randint(-8, A[2]), A[1] + rnd.randint(-8, A[3]), rnd.randint(1, 14), rnd.randint(1, 14), F4,
                      rnd.choice((0, 32, 65, 66, 67, 68, 69, 70)), rnd.choice((0, 32, 65, 66, 67, 68, 69, 70)),
                      rnd.choice((0xFF, 0, 5, 15)), rnd.randint(0, 15) | rnd.choice((0, 0x20))) for _ in range(rnd.randint(1, 24))]
            noise = rnd.randint(0, n - 1)
            data = [m19(5888 // 4, struct.pack("<HHH", 1, 0, 6000 // 4) + bytes(2)), m19(6000 // 4, _cells(cells, a4, noise))]
            sg = seg2(GLYPHS, n, kind=0, src=5888 // 4, ease=ease, xL=x, xR=x, y=y, dxL=dx, dxR=dx, dy=dy, lvl0=lvl0, lvl1=lvl1,
                      h0=h0, opt=0x80 if mix else 0)
            pr, flags = prog2(track([sg], back, A)), 0
            cells_n += 1
        else:
            a4 = rnd.choice((AA, AB)); reveal = 0 if kind == 1 else rnd.choice((1, 2))
            rec = (rnd.randint(1, 14), rnd.randint(1, 7), rnd.randint(2, 12), rnd.randint(2, 12), rnd.randint(0, 15), rnd.randint(0, 15),
                   reveal, rnd.randint(0, 15), rnd.randint(0, 10), rnd.randint(1, 4))
            cols, trail, cw, ch, hl, tl, rv, fl, sp, fk = rec
            data = [m19(5888 // 4, _rain(cols, trail, cw, ch, F4, a4, hl, tl, rv, fl, sp, fk))]
            sg = seg2(GLYPHS, n, kind=1, src=5888 // 4, ease=ease, xL=x, xR=x, y=y, dxL=dx, dxR=dx, dy=dy, lvl0=lvl0, lvl1=lvl1,
                      h0=h0, opt=0x80 if mix else 0)
            pr, flags = (prog2(track([sg], back, A)), 0) if reveal == 0 else (prog2(track([sg], NONE, A), flags=OWN), OWN)
            rain_n += 1
        rd = "fpx %d %d %d %d" % A
        paint = "msg " + batch_hex(bytes([21]) + rect(0, 0, 640, 480) + bytes([rnd.randint(0, 15)]),
                                   *[bytes([21]) + rect(A[0] + rnd.randint(0, A[2] - 1), A[1] + rnd.randint(0, A[3] - 1), rnd.randint(1, 20),
                                                        rnd.randint(1, 20)) + bytes([rnd.randint(0, 15)]) for _ in range(6)])
        lines = run(arm + [paint] + data + [rd, "px %d %d %d %d" % A, m19(16, pr), "tick 1000", play(0), rd] +
                    [x_ for j in range(1, n) for x_ in (f"tick {1000 + 34 * j}", "wake", rd)])
        runs += 1
        pics = [x_[0] for x_ in val(lines, "fpx")]
        if rcs(lines)[-1] != 0 or len(pics) != n + 1:
            bad.append((i, "rc", rcs(lines)[-1])); continue
        shadow = grid(val(lines, "px")[0][0], A)
        base0 = grid(pics[0], A)
        prev = base0
        for k in range(1, n + 1):
            E = _E(ease, n, k); X, Y = x + _mul12(dx, E), y + _mul12(dy, E); lvl = lvl0 + _mul12(lvl1 - lvl0, E)
            if kind == 0:
                b = {q: back for q in base0}
                out = cells_model(b, A, cells, ALPHA[a4], noise, n, seed, k, lvl, X, Y)
            elif kind == 1:
                b = {q: back for q in base0}
                out = rain_model(b, shadow, A, rec, ALPHA[a4], seed, k, E, lvl, X, Y)
            else:
                out = rain_model(prev, shadow, A, rec, ALPHA[a4], seed, k, E, lvl, X, Y)
            prev = out
            if flat(out, A) != pics[k]:
                bad.append((i, kind, k)); break
    print("  note  %d programs (%d CELLS, %d RAIN), %d host runs; the first differing (program, kind, step): %s" % (
          72, cells_n, rain_n, runs, bad[:3]))
    check("72 random GLYPHS programs (CELLS with moving offsets and tags; RAIN moving; RAIN in place, still, OWN) equal the"
          " text's function at every step", bad, [])

    print("-- C3 F4: the fold invariant for random rain in place (still offsets; any cell size, glyphs larger than cells)")
    diff, taken, total = [], 0, 0
    for i in range(48):
        A = rarea(); n = rnd.randint(3, 10)
        cols, trail, cw, ch = rnd.randint(1, 14), rnd.randint(1, 8), rnd.randint(2, 12), rnd.randint(2, 12)
        rv = rnd.choice((1, 2))
        RR = _rain(cols, trail, cw, ch, F4, rnd.choice((AA, AB)), rnd.randint(0, 15), rnd.randint(0, 15), rv, rnd.randint(0, 15),
                   rnd.randint(0, 12), rnd.randint(1, 4))
        x, y = rnd.randint(-12, 12), rnd.randint(-12, 12)
        sg = seg2(GLYPHS, n, kind=1, src=5888 // 4, ease=rnd.choice((0, 1)), xL=x, xR=x, y=y, lvl0=rnd.randint(0, 15),
                  lvl1=rnd.randint(0, 15), h0=rnd.randint(0, 0xFFFF))
        pr = prog2(track([sg], NONE, A), flags=OWN)
        ticks = [1000 + 34 * j for j in range(1, n)]
        def sched(sub):
            cmds = arm + [RR and m19(5888 // 4, RR), m19(16, pr), "tick 1000", play(0), "crc"]
            for tk in sub: cmds += [f"tick {tk}", "wake", "crc"]
            lines = run(cmds)
            return rcs(lines)[-1 - len(sub)], [l.split()[2] for l in lines if l.startswith("crc ")]
        rc, full = sched(ticks)
        if rc != 0: diff.append((i, "rc", rc)); continue
        taken += 1
        for trial in range(3):
            sub = sorted(rnd.sample(ticks[:-1], rnd.randint(0, max(0, n - 2)))) + [ticks[-1]]
            _, got = sched(sub)
            total += 1
            ks = lambda tk: min(n, 1 + (tk - 1000) // 34)
            if len(got) != len(sub) + 1 or any(got[j + 1] != full[ks(tk) - 1] for j, tk in enumerate(sub)):
                diff.append((i, trial))
    print("  note  %d programs, %d taken, %d schedule runs; differing: %s" % (48, taken, total, diff[:4]))
    check("48 random rain-in-place programs x 3 random schedules: every common step and step T alike (the fold invariant)",
          (taken, diff), (48, []))

# ---- C3 F5 (Damage FIRMWARE.md §7.5): the two-axis DRAW and the source window — a model written from the text ----
def draw2_model(base, area, pix, w, wrow, h, X0, Y0, H, W, anchor, lut, transparent):
    """a source w wide whose rows wrow .. wrow + h - 1 are the source (the window; h its height), drawn W x H (0: unscaled)
    at (X0, Y0) moved by the anchors (vertical bits 0-1, horizontal 2-3: 0 top/left, 1 centre (s - S) >> 1, 2 s - S),
    output column c from source column (2c + 1)·w / (2W), row r from (2r + 1)·h / (2H), through `lut`, a source 0 not drawn
    when transparent, clipped to the area"""
    l, t, aw, ah = area
    out = dict(base)
    def off(a, s_, S): return ((s_ - S) >> 1) if a == 1 else (s_ - S) if a == 2 else 0
    y = Y0 + (off(anchor & 3, h, H) if H else 0)
    x = X0 + (off((anchor >> 2) & 3, w, W) if W else 0)
    for r in range(H or h):
        py = y + r
        if not (t <= py < t + ah): continue
        sr = wrow + (scale_row(r, h, H) if H else r)
        for c in range(W or w):
            px = x + c
            if not (l <= px < l + aw): continue
            v = pix[sr * w + (scale_row(c, w, W) if W else c)]
            if transparent and v == 0: continue
            out[(px, py)] = lut[v]
    return out

def rand_record(rnd, w, h):
    pix, v = [], rnd.randint(0, 15)
    while len(pix) < w * h:
        if rnd.random() < 0.4: v = rnd.randint(0, 15)
        pix += [v] * rnd.randint(1, 9)
    return pix[:w * h]

def f5_draw_checks(check, kf):
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def grid(hexs, area):
        l, t, w, h = area
        return {(l + c, t + r): int(hexs[r * w + c], 16) for r in range(h) for c in range(w)}
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    rnd = random.Random(0xF5)
    REC4 = 400                                                       # the record at off4 400 (byte 1600)
    def run_draw(pix, w, h, A, back, sg, n, extra=(), flags=0):
        rec = struct.pack("<HH", w, h) + rle1(pix)
        pr = prog2(track([sg], back, A), flags=flags)
        rd = "fpx %d %d %d %d" % A
        lines = run(arm + list(extra) + [m19(REC4, rec), "px %d %d %d %d" % A, m19(16, pr), "tick 1000", play(0), rd] +
                    [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)])
        return lines, [x[0] for x in val(lines, "fpx")]
    def want_steps(pix, w, A, back, n, ease, x, y, dx, dy, lvl0, lvl1, h0, h1, w0, w1, aux0, aux1, anchor, opt, h):
        wrow, wh = (aux0, aux1) if aux1 else (0, h)
        base = {(A[0] + c, A[1] + r): back for r in range(A[3]) for c in range(A[2])}
        out = []
        for k in range(1, n + 1):
            E = _E(ease, n, k)
            H = h0 + _mul12(h1 - h0, E) if (h0 | h1) else 0
            W = w0 + _mul12(w1 - w0, E) if (w0 | w1) else 0
            lvl = lvl0 + _mul12(lvl1 - lvl0, E)
            out.append(flat(draw2_model(base, A, pix, w, wrow, wh, x + _mul12(dx, E), y + _mul12(dy, E), H, W, anchor,
                                        vlut((opt & 0x20) | lvl), opt & 0x10), A))
        return out

    print("-- C3 F5: the two-axis DRAW of a record against §7.5's maps, anchors and window (fixed cases)")
    pix = rand_record(rnd, 23, 17)
    A = (101, 83, 120, 90)
    for what, kw in (("width 23 -> 61, centre-left anchor (0x04)", dict(w0=23, w1=61, anchor=0x04)),
                     ("width 40 -> 7 right, height 17 -> 40 bottom (0x0A)", dict(w0=40, w1=7, h0=17, h1=40, anchor=0x0A)),
                     ("both axes 5 -> 90 centred (0x05), transparent and inverse", dict(w0=5, w1=90, h0=5, h1=90, anchor=0x05, opt=0x30)),
                     ("a window, rows 4..12 (aux0 4, aux1 9), unscaled, moving", dict(aux0=4, aux1=9, dx=13, dy=-7)),
                     ("a window, rows 0..2, scaled 3 -> 50 tall and 23 -> 100 wide, past the area", dict(aux0=0, aux1=3, h0=3, h1=50, w0=23, w1=100, dx=60)),
                     ("the last row only (aux0 16, aux1 1), 1 -> 30 tall, centred both", dict(aux0=16, aux1=1, h0=1, h1=30, w0=23, w1=11, anchor=0x05))):
        n, ease = 6, kw.get("ease", 0)
        args = dict(x=kw.get("x", 110), y=kw.get("y", 90), dx=kw.get("dx", 0), dy=kw.get("dy", 0), lvl0=15, lvl1=kw.get("lvl1", 9),
                    h0=kw.get("h0", 0), h1=kw.get("h1", 0), w0=kw.get("w0", 0), w1=kw.get("w1", 0), aux0=kw.get("aux0", 0),
                    aux1=kw.get("aux1", 0), anchor=kw.get("anchor", 0), opt=kw.get("opt", 0))
        sg = seg2(DRAW, n, src=REC4, ease=ease, xL=args["x"], xR=args["x"], y=args["y"], dxL=args["dx"], dxR=args["dx"], dy=args["dy"],
                  lvl0=15, lvl1=args["lvl1"], h0=args["h0"], h1=args["h1"], w0=args["w0"], w1=args["w1"], aux0=args["aux0"],
                  aux1=args["aux1"], anchor=args["anchor"], opt=args["opt"])
        lines, pics = run_draw(pix, 23, 17, A, 3, sg, n)
        want = want_steps(pix, 23, A, 3, n, ease, h=17, **args)
        check(f"DRAW v2, {what}: steps 1..{n} equal the text's function", (rcs(lines)[-1], pics == want), (0, True))

    print("-- C3 F5: random two-axis DRAWs (records up to 64 x 48, windows, both scales, anchors, levels, eases)")
    bad = []
    for i in range(60):
        w, h = rnd.randint(1, 64), rnd.randint(1, 48)
        pix = rand_record(rnd, w, h)
        A = (rnd.randint(0, 520), rnd.randint(0, 400), rnd.randint(8, 120), rnd.randint(8, 80))
        n, ease = rnd.randint(1, 7), rnd.choice((0, 1))
        aux1 = rnd.choice((0, rnd.randint(1, h)))
        aux0 = rnd.randint(0, h - aux1) if aux1 else 0
        sc = lambda: (rnd.randint(1, 160), rnd.randint(1, 160)) if rnd.random() < 0.6 else (0, 0)
        (h0, h1), (w0, w1) = sc(), sc()
        args = dict(x=A[0] + rnd.randint(-40, A[2]), y=A[1] + rnd.randint(-40, A[3]), dx=rnd.randint(-50, 50), dy=rnd.randint(-50, 50),
                    lvl0=rnd.randint(0, 15), lvl1=rnd.randint(0, 15), h0=h0, h1=h1, w0=w0, w1=w1, aux0=aux0, aux1=aux1,
                    anchor=rnd.choice((0, 1, 2)) | (rnd.choice((0, 1, 2)) << 2), opt=rnd.choice((0, 0x10, 0x20, 0x30)))
        sg = seg2(DRAW, n, src=REC4, ease=ease, xL=args["x"], xR=args["x"], y=args["y"], dxL=args["dx"], dxR=args["dx"], dy=args["dy"],
                  lvl0=args["lvl0"], lvl1=args["lvl1"], h0=h0, h1=h1, w0=w0, w1=w1, aux0=aux0, aux1=aux1, anchor=args["anchor"],
                  opt=args["opt"])
        back = rnd.randint(0, 15)
        lines, pics = run_draw(pix, w, h, A, back, sg, n)
        if rcs(lines)[-1] != 0 or pics != want_steps(pix, w, A, back, n, ease, h=h, **args): bad.append((i, rcs(lines)[-1]))
    check("60 random two-axis DRAWs equal the text's function at every step", bad, [])

    print("-- C3 F5: a scaled DRAW of `new` (§7.5: the source this lens's area of the shadow)")
    stripes = "msg " + batch_hex(*[bytes([21]) + rect(150 + 3 * i, 120 + (i % 7), 2, 60) + bytes([(i * 5) % 16]) for i in range(30)])
    A = (151, 121, 77, 49)
    for what, kw in (("23 rows -> the area's 49 and 77 columns -> 30, centred both", dict(h0=23, h1=49, w0=77, w1=30, anchor=0x05)),
                     ("1 -> 98 columns right, unscaled rows, transparent", dict(w0=1, w1=98, anchor=0x08, opt=0x10))):
        n = 5
        sg = seg2(DRAW, n, kind=SRC_NEW, xL=A[0], xR=A[0], y=A[1], lvl0=15, lvl1=15, h0=kw.get("h0", 0), h1=kw.get("h1", 0),
                  w0=kw["w0"], w1=kw["w1"], anchor=kw["anchor"], opt=kw.get("opt", 0))
        pr = prog2(track([sg], 6, A), flags=OWN)
        rd = "fpx %d %d %d %d" % A
        lines = run(arm + [stripes, "px %d %d %d %d" % A, m19(16, pr), "tick 1000", play(0), rd] +
                    [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)])
        S = grid(val(lines, "px")[0][0], A)
        spix = [S[(A[0] + c, A[1] + r)] for r in range(A[3]) for c in range(A[2])]
        base = {q: 6 for q in S}
        want = []
        for k in range(1, n + 1):
            E = _E(0, n, k)
            H = kw.get("h0", 0) + _mul12(kw.get("h1", 0) - kw.get("h0", 0), E) if kw.get("h0") else 0
            W = kw["w0"] + _mul12(kw["w1"] - kw["w0"], E)
            want.append(flat(draw2_model(base, A, spix, A[2], 0, A[3], A[0], A[1], H, W, kw["anchor"], vlut(15), kw.get("opt", 0) & 0x10), A))
        check(f"DRAW of `new`, {what}: steps 1..{n} equal the text's function", (rcs(lines)[-1], [x[0] for x in val(lines, "fpx")] == want),
              (0, True))

    print("-- C3 F5: a COMMIT of a version-2 program writes END on the fast path (the window and both scales)")
    pix = rand_record(rnd, 30, 20)
    A = (40, 40, 100, 60)
    sg = seg2(DRAW, 4, src=REC4, xL=45, xR=45, y=44, lvl0=15, lvl1=12, h0=5, h1=33, w0=30, w1=71, aux0=6, aux1=9, anchor=0x05)
    pr = prog2(track([sg], 2, A))
    bnd = ["settings " + control(OP_FLAGS_SET, ALL | FLAG_BIND).hex(), M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    lines = run(arm + bnd + [m19(REC4, struct.pack("<HH", 30, 20) + rle1(pix)), m19(16, pr), M(commit_msg(0, 7, 0, 1)),
                             "px %d %d %d %d" % A])
    base = {(A[0] + c, A[1] + r): 2 for r in range(A[3]) for c in range(A[2])}
    want = flat(draw2_model(base, A, pix, 30, 6, 9, 45, 44, 33, 71, 0x05, vlut(12), 0), A)
    check("COMMIT of a version-2 DRAW (window rows 6..14, 9 -> 33 tall, 30 -> 71 wide, centred): END in the shadow equals the"
          " text's step T", (rcs(lines)[-1], val(lines, "px")[0][0] == want), (0, True))

    print("-- C3 F5: the window's edges and the W rules (§7.5; 5 at the walk, 12 at the values)")
    REC = struct.pack("<HH", 8, 6) + rle1([(i * 3) % 16 for i in range(48)])
    def plays(progs, extra=()):
        cmds = list(arm) + [m19(REC4, REC)] + list(extra)
        for pr in progs: cmds += [close(0xFF), m19(16, pr), play(0), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-3 * len(progs) + 2::3]
        return [x["refReason"] if rc else 0 for rc, x in zip(r, d)]
    A = (10, 10, 60, 40)
    D = lambda **kw: prog2(track([seg2(DRAW, 4, src=REC4, xL=12, y=12, lvl0=15, lvl1=15, **kw)], 2, A))
    check("the window: aux0 + aux1 = h (2 + 4 of 6) taken, one past (3 + 4) 5, aux1 0 with aux0 1 5, the whole record (0, 0) taken;"
          " aux0 substituted (pref 16) past the record 5",
          plays([D(aux0=2, aux1=4), D(aux0=3, aux1=4), D(aux0=1), D(), D(aux1=4, pref0=pref(16, 1))]) +
          [0], [0, 5, 5, 0, 0, 0])
    NW = lambda **kw: prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=12, y=12, lvl0=15, lvl1=15, **kw)], 2, A), flags=OWN)
    check("a DRAW of `new` with a window (aux0 1, aux1 2; or aux1 alone) is 5 (§7.5: kinds 2 and 4); without one taken",
          plays([NW(aux0=1, aux1=2), NW(aux1=2), NW()]), [5, 5, 0])
    lines = run(arm + [m19(REC4, REC), m19(16, D(aux0=1, aux1=4, pref0=pref(16, 0))), play(0, P=(1, 0, 0, 0)), "inst 0",
                       retarget(0, P=(3, 0, 0, 0)), "dmg", "inst 0"])
    check("a RETARGET whose new P moves a window past its record (aux0 1 -> 3, aux1 4 of 6) is 5 at its walk, the instance as it"
          " was", (dmg([l for l in lines if l.startswith("dmg ")])["refReason"], [l.split()[2:6] for l in lines if l.startswith("inst ")]),
          (5, [["1", "4", "1", "0"]] * 2))
    check("W: 0 -> 5 and 5 -> 0 12, 1 -> 2049 12, 1 -> 2048 taken; `self` with w0/w1 12; REVEAL with w0 5; a table driving W"
          " to 0 12", plays([D(w0=0, w1=5), D(w0=5, w1=0), D(w0=1, w1=2049), D(w0=1, w1=2048),
                             prog2(track([seg2(DRAW, 4, kind=SRC_SELF, xL=12, y=12, lvl0=15, lvl1=15, w0=4, w1=4)], 2, A)),
                             prog2(track([seg2(REVEAL, 4, src=REC4, xL=12, y=12, w0=4)], 2, A)),
                             D(w0=2, w1=20, ease=2, table=300)], [m19(300, table(1000, -2000, 3000, 4096))]),
          [12, 12, 12, 0, 12, 5, 12])
    def set_fire(prg):
        lines = run(arm + [m19(REC4, REC), "settings " + control(OP_FLAGS_SET, ALL | FLAG_BIND).hex(), m19(16, prg),
                           M(bset(0, ANY, UP, 0, 1, 0, prog4=16)), M(blst(0, count=8, shift=0, mark=1)), f"input {ANY} {UP} 0", "inst 0"])
        return rcs(lines)[-2], [int(l.split()[2]) for l in lines if l.startswith("inst ")][0]
    check("a SET walks no record: a window past the record (5 + 4 of 6) is taken at the SET and refused at the fire's walk (no"
          " instance opened); the same SET of a good window (2 + 4) fires and opens", [set_fire(D(aux0=5, aux1=4)), set_fire(D(aux0=2, aux1=4))],
          [(0, 0), (0, 1)])

    print("-- C3 F5: RETARGET restarts W from the width the track last drew (§7.2, §7.5)")
    pix = rand_record(rnd, 20, 10)
    A = (60, 60, 200, 40)
    sg = seg2(DRAW, 6, src=REC4, xL=70, xR=70, y=62, lvl0=15, lvl1=15, w0=20, w1=140, pref1=pref(15, 0))
    pr = prog2(track([sg], 2, A))
    rd = "fpx %d %d %d %d" % A
    lines = run(arm + [m19(REC4, struct.pack("<HH", 20, 10) + rle1(pix)), m19(16, pr), "tick 1000", play(0, P=(140, 0, 0, 0)), rd,
                       "tick 1034", "wake", rd, "tick 1068", "wake", rd, retarget(0, P=(50, 0, 0, 0)), "tick 1068", rd] +
                [x for j in range(1, 6) for x in (f"tick {1068 + 34 * j}", "wake", rd)])
    pics = [x[0] for x in val(lines, "fpx")]
    base = {(A[0] + c, A[1] + r): 2 for r in range(A[3]) for c in range(A[2])}
    W3 = 20 + _mul12(120, _E(0, 6, 3))                                  # the width drawn at step 3
    want = [flat(draw2_model(base, A, pix, 20, 0, 10, 70, 62, 0, W3 + _mul12(50 - W3, _E(0, 6, k)), 0, vlut(15), 0), A) for k in range(1, 7)]
    check("a DRAW 20 -> 140 wide retargeted after step 3 (W %d) to w1 50: the restarted steps ease from %d to 50" % (W3, W3),
          (rcs(lines)[-1], pics[3:] == want), (0, True))

# ---- C3 F5 (Damage FIRMWARE.md §7.7): PLAY-AFTER — written from the contract's text ----
def play_after(slot, after, period=34, prog4=64, tag=0x2222, P=(0, 0, 0, 0)):
    return "msg " + (bytes([26, 8, slot, period]) + struct.pack("<HHB", prog4, tag, after) + struct.pack("<4h", *P)).hex()
def m114s(lines):
    """each 114 body sent: its fields as a dict {field: value}"""
    out = []
    for l in sends(lines):
        b = bytes.fromhex(l.split()[3])
        for f, wt, v, raw in run_vectors._fields(b):
            if f == 114: out.append({g: x for g, w_, x, r_ in run_vectors._fields(v)})
    return out

def f5_after_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    A = (100, 100, 40, 20)
    OUT = prog2(track([seg2(FILL, 3, kind=9)], 9, A), flags=OWN)             # T 3, at off4 16
    IN = prog2(track([seg2(FILL, 2, kind=12)], 12, A), flags=OWN)            # T 2, at off4 64
    BND = prog2(track([seg2(FILL, 3, kind=5)], 2, A))                         # a bound (not OWN) program, at off4 96
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(16, OUT), m19(64, IN), m19(96, BND)]
    def insts(lines): return [[int(v) for v in l.split()[2:7]] for l in lines if l.startswith("inst ")]   # state T d ordinal t0
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def t40(lines):
        bodies = [run_vectors._fields(bytes.fromhex(l.split()[3]))[-1][2] for l in sends(lines) if l.split()[3][8:12] == "fa06"]
        return [[v for f, wt, v, raw in run_vectors._fields(b) if f == 40][0] for b in bodies]
    rd = "fpx %d %d %d %d" % A
    tel = "settings " + control(OP_TELEMETRY, 9).hex()

    print("-- C3 F5: PLAY-AFTER's check order (§7.2: 1, 15 EFFECTS, 12 slot/period/after, 12 OWN) and its refusal's body")
    def refuse(setup, msg):
        lines = run(setup + [msg, "dmg"])
        d = [dmg([l]) for l in lines if l.startswith("dmg ")][-1]
        b = m114s(lines)
        return (d["refReason"], b[-1].get(2), b[-1].get(3), b[-1].get(4)) if b else (d["refReason"], None)
    noeff = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, m19(64, IN)]
    short = "msg " + (bytes([26, 8, 1, 34]) + struct.pack("<HHB", 64, 0x2222, 0) + struct.pack("<3h", 0, 0, 0) + b"\0").hex()
    check("15 without EFFECTS; 1 for 16 B; 12 for after = slot, after 4, period 15; 12 for a program without OWN — each an"
          " outcome-2 114 carrying the slot (field 2) and the tag (field 3)",
          [refuse(noeff, play_after(1, 0)), refuse(arm, short), refuse(arm, play_after(1, 1)), refuse(arm, play_after(1, 4)),
           refuse(arm, play_after(1, 0, period=15)), refuse(arm, play_after(1, 0, prog4=96))],
          [(15, 1, 0x2222, 2), (1, 1, 0x2222, 2), (12, 1, 0x2222, 2), (12, 1, 0x2222, 2), (12, 1, 0x2222, 2), (12, 1, 0x2222, 2)])

    print("-- C3 F5: an out half and its in half (§7.7: t0, the waits, the deferred empty, field 40)")
    lines = run(arm + [play(0, prog4=16), rd, "tick 1010", play_after(1, 0), "inst 1", rd, tel, "tick 1050", "msg " +
                       batch_hex(bytes([21]) + rect(300, 300, 4, 4) + bytes([3])), "inst 1", "tick 1034", "wake", "tick 1068", "wake",
                       "inst 0", "inst 1", "plan", tel, "tick 1102", "wake", "inst 0", "inst 1", rd, "engstat", tel])
    I = insts(lines); px = [x[0] for x in val(lines, "fpx")]; pl = val(lines, "plan")[0]; tv = t40(lines)[-3:]   # the three asked
    b = m114s(lines)
    check("PLAY-AFTER at 1010 after a drawing owner (t0 1000, T 3, P 34): opened drawing, owning, d 0, t0 = 1000 + 3·34 = 1102;"
          " its own present draws nothing (the out half's step 1 stays); a phone frame at 1050 draws nothing of it either",
          (I[0][:3], I[0][4], px[1] == px[0] == "9" * 800, I[1][2]), ([1, 2, 0], 1102, True, 0))
    check("after the out half's step T (1068) nothing is due (act 0) and the plan's wait is t0 - now = 34; field 40 shows slot 1"
          " drawing with d 0 (bits 0-1 the two owners, bit 5)", (I[2][0], I[3][2], pl[:2], tv[0], tv[1]), (2, 0, ["0", "34"], 0x23, 0x23))
    check("at 1102 the in half draws its step 1 and empties the out half silently (no 114 for it then: its outcome-0 body"
          " went at its step T); field 40 then shows the owner only", (I[4][0], I[5][2], px[2], [x.get(4) for x in b if x.get(2) == 0],
          tv[2]), (0, 1, "c" * 800, [0], 0x02))

    print("-- C3 F5: a late out half: its step T and the in half's first step are never drawn by one present")
    lines = run(arm + [play(0, prog4=16), "tick 1010", play_after(1, 0), "tick 1300", "wake", "inst 0", "inst 1", rd, "plan",
                       "wake", "inst 0", "inst 1", rd])
    I = insts(lines); px = [x[0] for x in val(lines, "fpx")]
    check("at 1300 (past t0 1102) one wake draws the out half's step 3 only (the in half waited on the states as the present"
          " began); the next draws the in half's step 2 (k from t0, step 1 folded) and empties the out half",
          (I[0][0], I[1][2], px[0], val(lines, "plan")[0][0], I[2][0], I[3][:3], px[1]), (2, 0, "9" * 800, "1", 0, [2, 2, 2], "c" * 800))

    lines = run(arm + [play(0, prog4=16), "tick 1010", play_after(1, 0, period=20), "tick 1300", "plan"])
    check("a late out half (P 34, its step T due) and its in half (P 20) past t0: the plan's period is the out half's 34 —"
          " the waiting in half is not due (§7.7's plan, one period on)", val(lines, "plan")[0][:2], ["1", "34"])
    AF = (300, 300, 20, 10)
    lines = run(arm + [m19(200, prog2(track([seg2(FILL, 1, kind=4)], 4, AF), flags=OWN)), play(0, prog4=16), "tick 1010",
                       play_after(1, 0), close(0), play(0, prog4=200, tag=0x3333), "tick 1102", "wake", "inst 0", "inst 1"])
    I = insts(lines)
    check("the recorded owner closed by the phone and another owner played into its slot (another area): the in half's first"
          " step empties nothing though that owner is done as the present begins (the triple differs)", (I[0][0], I[1][2]), (2, 1))
    print("-- C3 F5: PLAY-AFTER after a done owner, a non-owner, an empty slot; a close of a waiting one")
    lines = run(arm + [play(0, prog4=16), "tick 1034", "wake", "tick 1068", "wake", "tick 1200", play_after(1, 0), "inst 0", "inst 1", rd])
    I = insts(lines)
    check("after a done owner: t0 = now (1200), and its own present draws step 1, emptying the out half at once",
          (I[0][0], I[1][2], I[1][4], val(lines, "fpx")[0][0]), (0, 1, 1200, "c" * 800))
    lines = run(arm + [play(0, prog4=96), "tick 1010", play_after(1, 0), "inst 0", "inst 1"])
    I = insts(lines)
    check("after a non-owner meeting its area: PLAY's close pass closes it (an outcome-1 body), nothing recorded, t0 now",
          (I[0][0], I[1][2], I[1][4], [x.get(4) for x in m114s(lines) if x.get(2) == 0]), (0, 1, 1010, [1]))
    lines = run(arm + ["tick 1010", play_after(1, 0), "inst 1"])
    check("after an empty slot: t0 now, its first step drawn by its own present", insts(lines)[0][2::2], [1, 1010])
    lines = run(arm + [play(0, prog4=16), "tick 1010", play_after(1, 0), close(1), "inst 1"])
    check("a CLOSE of a waiting in half (nothing drawn) is a close of a drawing instance: outcome 1, drawn 0",
          ([(x.get(4), x.get(6)) for x in m114s(lines) if x.get(2) == 1], insts(lines)[0][0]), ([(1, 0)], 0))

# ---- C3 F5 (Damage FIRMWARE.md §7.8): the ring list, SET's kind 3, field 18 — written from the contract's text ----
def blring(lst, items=0xFFFF, count=8, shift=0, pitch=32, mark=1, flags=1):
    return bytes([27, 4, lst]) + struct.pack("<HHhhBB", items, count, shift, pitch, mark, flags)
def m115s(lines):
    out = []
    for l in sends(lines):
        for f, wt, v, raw in run_vectors._fields(bytes.fromhex(l.split()[3])):
            if f == 115: out.append({g: x for g, w_, x, r_ in run_vectors._fields(v)})
    return out

def f5_ring_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND | FLAG_EFFECTS
    A = (10, 10, 20, 8)
    P1 = prog(track([seg(FILL, 2, kind=5)], 2, A))
    ITEMS = struct.pack("<5h", 100, 101, 102, 103, 104)                    # an item table of 5 at off4 300
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(16, P1), m19(300, ITEMS)]
    def lst(lines, n=0): return [x for x in blists(lines)]
    def rings(lines): return [int(l.split()[2]) for l in lines if l.startswith("ring ")]
    def refs(setup, msgs):
        cmds = list(setup)
        for m in msgs: cmds += [m, "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        return [x["refReason"] if rc else 0 for rc, x in zip(rcs(lines)[-len(msgs):], d)]

    print("-- C3 F5: LIST-RING (mode 27 sub 4): its length and flags, the shift modulo the count, a plain LIST and the empty table clear RING")
    check("13 B taken; 12 B 1; flags 2 12; flags 0x81 12; count 0 12", refs(arm, [M(blring(0)), M(blring(0)[:-1]), M(blring(0, flags=2)),
                                                                            M(blring(0, flags=0x81)), M(blring(0, count=0))]), [0, 1, 12, 12, 12])
    lines = run(arm + [M(blring(0, count=5)), "ring 0", M(blring(0, count=5, shift=7)), "blist 0", M(blring(0, count=5, shift=-9)), "blist 0",
                       M(blst(0, count=5, shift=0)), "ring 0", M(blst(0, count=5, shift=9)), "blist 0", M(blring(0, count=5, shift=3)), "blist 0",
                       M(blring(1, count=4, flags=0)), "ring 1", "settings " + FC_RELEASE.hex(), "settings " + FC_ACQUIRE.hex(),
                       "settings " + control(OP_FLAGS_SET, ALL).hex(), M(blst(2)), "ring 0"])
    L = blists(lines)
    check("RING set (1); cursor 0 + 7 mod 5 = 2; 2 - 9 mod 5 = 3 (Euclidean); a plain LIST clears RING (0) and a shift of 9 past"
          " 5 is then lost (0xFFFF); a lost cursor stays lost under LIST-RING; flags 0 sets no RING; the empty table (a release"
          " point, then the first mode 27) clears it", (rings(lines), [x[2] for x in L]), ([1, 0, 0, 0], [2, 3, 0xFFFF, 0xFFFF]))

    print("-- C3 F5: SET's kind 3 (EFFECTS armed, else 12) and a fire on a RING list (§7.8)")
    noeff = lease + ["settings " + control(OP_FLAGS_SET, ALL & ~FLAG_EFFECTS).hex(), "msg " + kf, m19(16, P1)]
    K3 = ((3, 5), (0, 0), (0, 0), (0, 0))
    check("a SET with a kind-3 parameter: 12 without EFFECTS, taken with it", [refs(noeff, [M(bset(0, ANY, UP, 0, 1, 0, params=K3))])[0],
                                                                                refs(arm, [M(bset(0, ANY, UP, 0, 1, 0, params=K3))])[0]], [12, 0])
    KK = ((1, 0), (2, 3), (3, 5), (1, 2))                                  # the item at v, v·pitch + 3, cursor + 5, the item at v + 2
    def fire(cursor, step, count=5, pitch=7, flags=1, params=KK, setup=arm, eid=None):
        lines = run(setup + [M(bset(0, ANY, UP if step > 0 else DOWN, 0, step, 0, params=params)),
                             M(blring(0, items=300 if count == 5 else 0xFFFF, count=count, shift=cursor, pitch=pitch, flags=flags)),
                             f"input {ANY} {UP if step > 0 else DOWN} 0", "blist 0"])
        b = m115s(lines)[-1]
        return (b.get(5), b.get(6), b.get(8), [b.get(f) for f in (10, 11, 12, 13)], b.get(18), blists(lines)[-1][2])
    s16 = lambda v: v - 65536 if v is not None and v > 32767 else v
    got = fire(4, 1)
    check("past the end (cursor 4, step +1, count 5): c' 0, v 5 — kind 1 the item at 5 mod 5 (100), kind 2 5·7 + 3 = 38, kind 3"
          " the cursor before + 5 = 9, kind 1 + 2 at 7 mod 5 (102); field 18 = 1; the list's cursor 0",
          (got[0], got[2], [s16(x) for x in got[3]], got[4], got[5]), (0, 0, [100, 38, 9, 102], 1, 0))
    got = fire(0, -1)
    check("past 0 (cursor 0, step -1): c' 4, v -1 — the item at 4 (104), -1·7 + 3 = -4, 0 + 5 = 5, the item at 1 (101); field 18",
          (got[0], got[2], [s16(x) for x in got[3]], got[4], got[5]), (0, 4, [104, -4, 5, 101], 1, 4))
    got = fire(1, 1)
    check("inside the list (1 -> 2): no field 18; the same parameters as a plain list's", (got[0], [s16(x) for x in got[3]], got[4], got[5]),
          (0, [102, 17, 6, 104], None, 2))
    check("a one-item RING list: a scroll is the edge (outcome 1); the cursor stays", fire(0, 1, count=1, params=((0, 0),) * 4)[0::5], (1, 0))
    lines = run(arm + [M(bset(0, RING, TAP, 0, 0, 0, params=((0, 0),) * 4)), M(blring(0, count=1)), f"input {RING} {TAP} 0", "blist 0"])
    check("a one-item RING list: a tap (step 0) is not the edge: drawn (outcome 0), no field 18", [(b.get(5), b.get(18)) for b in m115s(lines)],
          [(0, None)])
    got = fire(4, 1, pitch=8000, params=((2, 0), (0, 0), (0, 0), (0, 0)))
    check("kind 2 on a RING list outside s16 (v 5 · 8000 = 40000): 12", got[:2], (2, 12))
    disarm = ["settings " + control(OP_FLAGS_SET, ALL & ~FLAG_EFFECTS).hex()]   # a hand disarm of EFFECTS alone
    lines = run(arm + [M(bset(0, ANY, UP, 0, 1, 0, params=((0, 0),) * 4)), M(blring(0, count=5, shift=1))] + disarm + [f"input {ANY} {UP} 0", "blist 0"])
    lines2 = run(arm + [M(bset(0, ANY, UP, 0, 1, 0, params=K3)), M(blst(0, count=5, shift=1))] + disarm + [f"input {ANY} {UP} 0"])
    check("EFFECTS cleared by hand after the SET: a fire on a RING list 15, a fire on an entry with a kind-3 parameter 15",
          [(b.get(5), b.get(6)) for b in m115s(lines) + m115s(lines2)], [(2, 15), (2, 15)])

# ---- C3 F5 (Damage FIRMWARE.md §7.10): the plan's late step — the four host pins ----
def f5_late_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    P1 = prog(track([seg(FILL, 6, kind=5)], 2, (10, 10, 20, 8)))         # T 6, P 34
    P2 = prog(track([seg(FILL, 6, kind=7)], 2, (200, 10, 20, 8)))        # another, at off4 64
    def arm(flags): return lease + ["settings " + control(OP_FLAGS_SET, flags).hex(), "msg " + keyframe_hex(), m19(16, P1), m19(64, P2)]
    ON, OFF = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS, FLAG_DRAW2 | FLAG_ENGINE
    def waits(lines): return [int(l.split()[1]) for l in lines if l.startswith("wake ")]
    def d_of(lines): return [int(l.split()[4]) for l in lines if l.startswith("inst ")]
    print("-- C3 F5: the late step (§7.10): 1 tick only after a present that drew, with every due slot exactly one step late")
    # step 1 at 1000 (the PLAY's present); at 1034 step 2 is due: the wake draws it, and the present takes 34 ticks
    base = lambda f: arm(f) + [play(0, prog4=16), "tick 1034"]
    lines = run(base(ON) + ["puttick 34", "wake", "inst 0"])
    check("EFFECTS, progress (d 1 -> 2) and step 3 due at d + 1 after the put: the wait is 1 tick", (waits(lines), d_of(lines)), ([1], [2]))
    lines = run(base(ON) + ["eng claim", "wake", "eng letdown", "inst 0"])
    check("the copy hook lost the word (a door), so the present drew nothing (step 2 still due at d + 1): one period (34)",
          (waits(lines), d_of(lines)), ([34], [1]))
    lines = run(base(ON) + ["puttick 68", "wake", "inst 0"])
    check("a real overrun (the present took two periods: k = d + 2 after it): one period", (waits(lines), d_of(lines)), ([34], [2]))
    lines = run(base(OFF) + ["puttick 34", "wake", "inst 0"])
    check("EFFECTS clear: C2's wait (one period) with the same progress", (waits(lines), d_of(lines)), ([34], [2]))
    lines = run(arm(ON) + [play(0, prog4=16), "tick 1017", play(1, prog4=64), "tick 1034", "puttick 17", "wake", "inst 0", "inst 1"])
    check("two slots: slot 0 drew step 2 and slot 1 (t0 1017) is at d + 1 after the put: 1 tick", (waits(lines), d_of(lines)), ([1], [2, 1]))

# ---- C3 F5 (Damage FIRMWARE.md §7.12): the step budget — the terms, the cap, the sum, the chain rule — from the text ----
BUDGET_CAP = 8_000_000
def rle1_tokens(pix):
    """rle1's tokens as byte lengths with their pixel counts"""
    out, i = [], 0
    while i < len(pix):
        j = i
        while j < len(pix) and pix[j] == pix[i] and j - i < 255: j += 1
        out.append((j - i, 1 if j - i < 16 else 2)); i = j
    return out
def L_of(pix, w, r0=0, r1=None):
    """§7.12's L: the bytes of the tokens that hold a pixel of source rows [r0, r1)"""
    r1 = len(pix) // w if r1 is None else r1
    at, L = 0, 0
    for n, b in rle1_tokens(pix):
        if at < r1 * w and at + n > r0 * w: L += b
        at += n
    return L

def f5_budget_checks(check, kf):
    import random
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    def costs(lines): return [int(l.split()[2]) for l in lines if l.startswith("cost ")]
    rnd = random.Random(0xB0D)
    SMALL = rand_record(rnd, 24, 18)                                  # a 24 x 18 record at off4 400
    REC_S = m19(400, struct.pack("<HH", 24, 18) + rle1(SMALL))
    BIG = [(i * 7) % 16 if (i // 64) % 2 else (i * 7 + 1) % 16 for i in range(64 * 600)]   # neighbours differ: one token a pixel
    REC_B = struct.pack("<HH", 64, 600) + rle1([v if i % 2 else (v + 1) % 16 for i, v in enumerate(BIG)])
    BIGPIX = [v if i % 2 else (v + 1) % 16 for i, v in enumerate(BIG)]
    LB = L_of(BIGPIX, 64)
    def one(pr, extra=(), flags_=ALL, lens="R", cap4=0):
        st = ["lens " + lens] + lease[1:] + ["settings " + control(OP_FLAGS_SET, flags_).hex(), "msg " + kf]
        lines = run(st + [REC_S] + list(extra) + [m19(16, pr), play(0, cap4=cap4), "dmg", "cost 0"])
        r = rcs(lines)[-1]
        return (dmg([l for l in lines if l.startswith("dmg ")])["refReason"] if r else 0), costs(lines)[0]
    A = (40, 30, 37, 23); a = 37 * 23
    LS = L_of(SMALL, 24)

    print("-- C3 F5: each term of §7.12 against the text (the kept C, read through a host door)")
    D = lambda **kw: seg2(DRAW, 4, src=400, xL=42, xR=42, y=31, lvl0=15, lvl1=15, **kw)
    cases = [
        ("FILL over a level backdrop: 1,024 + A + A", prog2(track([seg2(FILL, 4, kind=5)], 2, A)), 1024 + 2 * a),
        ("WAIT then FILL: the larger segment's", prog2(track([seg2(WAIT, 2), seg2(FILL, 4, kind=5)], 2, A)), 1024 + 2 * a),
        ("a track with backdrop none inside an earlier one: 1,024 + 0 + A", prog2(track([seg2(FILL, 4, kind=5)], 2, A),
          track([seg2(FILL, 4, kind=6)], NONE, (41, 31, 10, 10))), 1024 + 2 * a + 1024 + 100),
        ("DRAW of a record: 26·L + 4·A", prog2(track([D()], 2, A)), 1024 + a + 26 * LS + 4 * a),
        ("DRAW of a record scaled in height only: the same", prog2(track([D(h0=5, h1=30)], 2, A)), 1024 + a + 26 * LS + 4 * a),
        ("DRAW of a record, its width scaling: 26·L + 10·A + w·Ha", prog2(track([D(w0=24, w1=50)], 2, A)), 1024 + a + 26 * LS + 10 * a + 24 * 23),
        ("DRAW of a window (rows 5..11): L the window's tokens", prog2(track([D(aux0=5, aux1=7)], 2, A)), 1024 + a + 26 * L_of(SMALL, 24, 5, 12) + 4 * a),
        ("REVEAL of a record: 26·L + 4·A", prog2(track([seg2(REVEAL, 4, src=400, xL=42, xR=42, y=31)], 2, A)), 1024 + a + 26 * LS + 4 * a),
        ("REVEAL of a level: A", prog2(track([seg2(REVEAL, 4, kind=3, src=7, xL=42, xR=42, y=31, dxL=10, dxR=10, dy=10)], 2, A)), 1024 + 2 * a),
        ("DRAW of `new`: 3·A; its width scaling: 10·A", prog2(track([seg2(DRAW, 4, kind=4, xL=40, xR=40, y=30, lvl0=15, lvl1=15)], 2, A),
          track([seg2(DRAW, 4, kind=4, xL=100, xR=100, y=100, lvl0=15, lvl1=15, w0=10, w1=20)], 2, (100, 100, 20, 10)), flags=OWN),
          1024 + a + 3 * a + 1024 + 200 + 2000),
        ("REVEAL of `new`: A; the backdrop `new`: A", prog2(track([seg2(REVEAL, 4, kind=4, xL=40, xR=40, y=30)], BNEW, A), flags=OWN), 1024 + 2 * a),
        ("PIECES (layer new): 3·A", prog2(track([seg2(PIECES, 4, kind=4, aux0=0x0101)], 2, A), flags=OWN), 1024 + a + 3 * a),
        ("SHRINK: 3·A; its width scaling: 13·A", prog2(track([seg2(SHRINK, 4)], NONE, A), flags=OWN), 1024 + 3 * a),
        ("SHRINK with w0/w1: 3·A + 10·A", prog2(track([seg2(SHRINK, 4, w0=37, w1=10)], NONE, A), flags=OWN), 1024 + 13 * a),
        ("LAND adds its owned rect's area", prog2(track([seg2(FILL, 4, kind=5)], 2, A), track([seg2(FILL, 4, kind=6)], 3, (90, 60, 10, 10)),
          flags=OWN | LAND), 1024 + 2 * a + 1024 + 200 + (100 - 40) * (70 - 30)),
    ]
    got = [one(pr) for _, pr, _ in cases]
    for (what, pr, want), g in zip(cases, got):
        check(f"C, {what}", g, (0, want))
    cap_self = one(prog2(track([seg2(FILL, 4, kind=5)], SELF, (40, 30, 20, 10))), cap4=4000)
    check("C, the backdrop `self`: 10·A (a version-2 PLAY's capture)", cap_self, (0, 1024 + 10 * 200 + 200))
    AL, AR = (40, 30, 30, 30), (300, 30, 30, 30)
    pl = prog2(track([seg2(DRAW, 4, src=400, xL=42, xR=302, y=31, lvl0=15, lvl1=15, w0=24, w1=40)], 2, AL, areaR=AR))
    pd = prog2(track([seg2(DRAW, 4, src=400, xL=42, xR=302, y=31, lvl0=15, lvl1=15, w0=24, w1=40)], 2, AL, areaR=(300, 40, 50, 10)))
    check("per-lens rects (30 x 30 at x 40 and at x 300): both lenses keep the same C; rects of different sizes are refused 2"
          " (§5.5's areas, before the budget) on both", [one(pl, lens="R"), one(pl, lens="L"), one(pd, lens="R")[0], one(pd, lens="L")[0]],
          [(0, 1024 + 900 + 26 * LS + 9000 + 24 * 30)] * 2 + [2, 2])

    print("-- C3 F5: GLYPHS' terms (codes 0 and 32 adding nothing)")
    writes, F4, AA, AB = glyphs_setup()
    wh = {c: GLYPHS_DEF[c][0] * GLYPHS_DEF[c][1] for c in GLYPHS_DEF}
    gl = {c: len(rle1(glyph_pixels(c))) for c in GLYPHS_DEF}
    Ac = (40, 40, 96, 48)
    cells = [(40, 40, 9, 10, F4, 65, 70, 1, 15), (60, 40, 120, 60, F4, 0, 32, 7, 15), (80, 50, 9, 10, F4, 32, 66, 0xFF, 15)]
    aLg, aG = max(gl.values()), max(wh.values())                      # alphabet A holds all six
    want = 0
    for bx, by, bw, bh, f4, old, new, fill, opt in cells:
        Lc = max([aLg] + [gl[c] for c in (old, new) if c not in (0, 32)])
        gc = max([aG] + [wh[c] for c in (old, new) if c not in (0, 32)])
        want += min(bw, 96) * min(bh, 48) + 16 * Lc + 10 * gc + 64
    CT = m19(5888 // 4, struct.pack("<HHH", 1, 0, 6000 // 4) + bytes(2))
    pr = prog2(track([seg2(GLYPHS, 7, kind=0, src=5888 // 4, lvl0=15, lvl1=15)], 3, Ac))
    check("CELLS: Σ (min(bw, Wa)·min(bh, Ha) + 16·Lg_c + 10·g_c + 64), the alphabet's glyphs in every cell's, a box past the area"
          " cut to it", one(pr, extra=writes + [CT, m19(6000 // 4, _cells(cells, AA, 2))]), (0, 1024 + 96 * 48 + want))
    cells32 = [(40, 40, 9, 10, F4, 0, 32, 1, 15)]
    A32 = m19(5184 // 4 + 16, _alpha([32]))
    check("CELLS: a cell that names no glyph (codes 0 and 32, an alphabet of 32 only) counts its box and 64",
          one(pr, extra=writes + [A32, CT, m19(6000 // 4, _cells(cells32, 5184 // 4 + 16, 1))]), (0, 1024 + 96 * 48 + 90 + 64))
    B = (60, 50, 80, 60)
    RR = lambda a4: _rain(8, 3, 10, 12, F4, a4, 15, 4, 0, 1, 3, 2)
    prr = prog2(track([seg2(GLYPHS, 8, kind=1, src=5888 // 4, lvl0=15, lvl1=15)], 2, B))
    LgB = max(gl[c] for c in (65, 67, 70))
    check("RAIN: A + cols·trail·(cw·ch + 64 + G), G = 16·Lg + 10·cw·ch over the alphabet's codes other than 32; an alphabet of"
          " 32 only: G = 0", [one(prr, extra=writes + [m19(5888 // 4, RR(AB))]), one(prr, extra=writes + [A32, m19(5888 // 4, RR(5184 // 4 + 16))])],
          [(0, 1024 + 4800 + 4800 + 8 * 3 * (120 + 64 + 16 * LgB + 1200)), (0, 1024 + 4800 + 4800 + 8 * 3 * (120 + 64))])

    print("-- C3 F5: the cap (8,000,000): exactly at it taken, one over 12 — one instance, a second one, a done one, the chain rule")
    def bigC(h, w=64): return 1024 + 640 * h + 26 * LB + 10 * 640 * h + w * h
    def build(target, y0, H):
        """tracks over the rect (0, y0, 640, H) whose C is exactly `target`: W-scaled DRAWs of the big record, then FILL
        tracks with backdrop none inside the first"""
        def fillers(R):
            out = []
            while R > 0:
                Af = R - 1024
                if Af < 1: return None
                ex = next(((w_, Af // w_) for w_ in range(640, 0, -1) if Af % w_ == 0 and Af // w_ <= H), None)
                if ex: out.append(ex); break
                k = min((Af - 1025) // 640, H)
                if k < 1: return None
                out.append((640, k)); R -= 1024 + 640 * k
            return out
        for nb in range(1, 8):
            for h in range(H, 0, -1):
                rem = target - (nb - 1) * bigC(H) - bigC(h)
                fl = fillers(rem) if rem > 1024 else None
                if fl is not None and nb + len(fl) <= 8:
                    sg = lambda hh: track([seg2(DRAW, 4, src=1200, xL=0, xR=0, y=y0, lvl0=15, lvl1=15, w0=64, w1=640, h0=hh, h1=hh)],
                                          2, (0, y0, 640, hh))
                    trs = [sg(H)] * (nb - 1) + [sg(h)] + [track([seg2(FILL, 4, kind=9)], NONE, (0, y0, fw, fh)) for fw, fh in fl]
                    return trs
        raise ValueError("no plan")
    big = [m19(1200, REC_B)]
    def plays_at(progs, setup=()):
        """PLAY each (prog4, slot, tracks, flags, sub) in turn — every program written first (a cache write that met an open
        instance's read range would close it); each one's refusal reason (0 taken) and the kept Cs"""
        cmds = list(arm) + big + list(setup) + [m19(p4, prog2(*trs, flags=fl)) for p4, slot, trs, fl, extra in progs]
        for p4, slot, trs, fl, extra in progs:
            cmds += list(extra(slot, p4)) + ["dmg"]
        cmds += ["cost 0", "cost 1", "cost 2"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)
        return [x["refReason"] for x in d], costs(lines)
    P = lambda slot, p4: [play(slot, prog4=p4)]
    got = plays_at([(16, 0, build(BUDGET_CAP, 0, 480), 0, P)]), plays_at([(16, 0, build(BUDGET_CAP + 1, 0, 480), 0, P)])
    check("one instance at C = 8,000,000 taken (its C kept); at 8,000,001 refused 12", (got[0][0][-1:] == [0] and got[0][1][0], got[1][0][-1]),
          (BUDGET_CAP, 12))
    half = lambda t, y: build(t, y, 240)
    got = [plays_at([(16, 0, half(5_000_000, 0), 0, P), (200, 1, half(3_000_001, 240), 0, P)]),
           plays_at([(16, 0, half(5_000_000, 0), 0, P), (200, 1, half(3_000_000, 240), 0, P)])]
    check("a second instance (another area) taking the sum to 8,000,001: 12; to 8,000,000: taken",
          [g[1][:2] for g in got], [[5_000_000, 0], [5_000_000, 3_000_000]])
    got = plays_at([(16, 0, half(5_000_000, 0), 0, P), (150, 1, half(5_000_000, 0), 0, P)])
    check("a PLAY whose area meets another slot's instance does not count the instance its close set closes: 5,000,000 in"
          " slot 0, then 5,000,000 over the same area in slot 1 taken (slot 0 closed): both refusal reasons 0", got[0], [0, 0])
    done = lambda slot, p4: [play(slot, prog4=p4), "tick 1034", "wake", "tick 1068", "wake", "tick 1102", "wake"]
    got = plays_at([(16, 0, half(5_000_000, 0), 0, done), (200, 1, half(3_000_001, 240), 0, P)])
    check("a done instance is not counted: 5,000,000 done, then 3,000,001 taken", got[1][:2], [5_000_000, 3_000_001])
    pa = lambda slot, p4: [play_after(slot, 0, prog4=p4)]
    got = [plays_at([(16, 0, half(5_000_000, 0), OWN, P), (150, 1, half(5_000_000, 0), OWN, pa), (280, 2, half(3_000_000, 240), 0, P)]),
           plays_at([(16, 0, half(5_000_000, 0), OWN, P), (150, 1, half(5_000_000, 0), OWN, pa), (280, 2, half(3_000_001, 240), 0, P)])]
    check("the chain rule: an out half (5,000,000) and its PLAY-AFTER (5,000,000) count as the larger: taken (a sum between the"
          " larger and the total); a third instance then at 3,000,000 taken, at 3,000,001 12", [g[1] for g in got],
          [[5_000_000, 5_000_000, 3_000_000], [5_000_000, 5_000_000, 0]])

    print("-- C3 F5: RETARGET, COMMIT, a fire, version 1")
    base = [track([seg2(DRAW, 4, src=1200, xL=0, xR=0, y=0, lvl0=15, lvl1=15, h0=10, h1=10, pref0=pref(15, 0))], 2, (0, 0, 640, 10))]
    c_un = 1024 + 6400 + 26 * LB + 4 * 6400                          # w1 = P0 = 0: unscaled (w0 = w1 = 0)
    c_sc = 1024 + 6400 + 26 * LB + 10 * 6400 + 64 * 10               # P0 = 640: scaled
    rest = build(BUDGET_CAP - c_sc + 1, 10, 470)
    lines = run(arm + big + [m19(16, prog2(*(base + rest))), play(0, P=(0, 0, 0, 0)), "cost 0", "inst 0",
                             retarget(0, P=(640, 0, 0, 0)), "dmg", "cost 0", "inst 0"])
    c = costs(lines); ins = [l.split()[2:11] for l in lines if l.startswith("inst ")]   # state .. the END CRC
    check("a RETARGET whose new parameters scale a width, taking C one over the cap: 12, the instance as it was (its C, its"
          " fields)", (c[0] == c[1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"], ins[0] == ins[1]), (True, 12, True))
    bnd = ["settings " + control(OP_FLAGS_SET, ALL | FLAG_BIND).hex(), M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    def commit_of(t):
        lines = run(arm + big + bnd + [m19(16, prog2(*build(t, 0, 480))), M(commit_msg(0, 7, 0, 1)), "dmg"])
        return rcs(lines)[-1] == 0 or dmg([l for l in lines if l.startswith("dmg ")])["refReason"]
    check("a COMMIT of a version-2 program: its own C at 8,000,000 taken, at 8,000,001 12", [commit_of(BUDGET_CAP), commit_of(BUDGET_CAP + 1)],
          [True, 12])
    def fire_of(t):
        lines = run(arm + big + bnd[:1] + [m19(16, prog2(*build(t, 0, 480))), M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0)),
                                           f"input {ANY} {UP} 0"])
        b = m115s(lines)[-1]
        return b.get(5), b.get(6)
    check("a fire of a version-2 program: its C at 8,000,000 drew (outcome 0), at 8,000,001 refused 12", [fire_of(BUDGET_CAP), fire_of(BUDGET_CAP + 1)],
          [(0, 0), (2, 12)])
    v1 = prog(*[track([seg(DRAW, 4, src=1200, xL=0, xR=0, y=0, lvl0=15, lvl1=15)], 2, (0, 0, 640, 96))] * 7)
    c1 = 7 * (1024 + 61440 + 26 * LB + 4 * 61440)
    lines = run(arm + big + [m19(16, v1), m19(240, prog2(track([seg2(FILL, 4, kind=5)], 2, (0, 300, 10, 10)))), play(0), "cost 0",
                             play(1, prog4=240), "dmg", "cost 1"])
    check("a version-1 program over the cap (C %d) is taken and keeps its C; a version-2 PLAY beside it (another area) is"
          " refused 12 by the sum its C enters" % c1, (costs(lines), dmg([l for l in lines if l.startswith("dmg ")])["refReason"]),
          ([c1, 0], 12))

    print("-- C3 F5: A'1 — legal cells whose C passes 2^32 (a 32-bit sum would wrap under the cap)")
    G = struct.pack("BB", 255, 255) + bytes([0x10 | (i % 2) for i in range(65025)])   # 65,025 one-pixel tokens
    ent = {65: 0x4000 // 4 * 1}
    big_lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_SIZE, 256).hex(),
                 "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    GLY4, FONT4, ALPHA4, TABLE4 = 0x10000 // 4, 0x30000 // 4, 0x30200 // 4, 0x30300 // 4
    per = 26 * 65025 + 64                                             # a cell's glyph terms and its 64
    trk_area = (0, 0, 16, 16)
    n_cells = [320] * 7
    base8 = 8 * (1024 + 256)
    # the eighth track's cells, each box 1 x 1 (+1): land C just past 2^32
    cur = base8 + sum(n * (per + 1) for n in n_cells)
    n8 = (2 ** 32 - cur) // (per + 1) + 1
    C_A1 = cur + n8 * (per + 1)
    lists = [n_cells[i] if i < 7 else n8 for i in range(8)]
    writes = [m19(GLY4, G), m19(FONT4, _font({65: GLY4})), m19(ALPHA4, _alpha([65]))]
    table = struct.pack("<HH", 8, 0) + b"".join(struct.pack("<H", 0x31000 // 4 + 0x1000 // 4 * i) for i in range(8))
    writes += [m19(TABLE4, table)]
    for i, n in enumerate(lists):
        writes.append(m19(0x31000 // 4 + 0x1000 // 4 * i, _cells([(0, 0, 1, 1, FONT4, 65, 65, 1, 15)] * n, ALPHA4, 1)))
    pr = prog2(*[track([seg2(GLYPHS, 7, kind=0, src=TABLE4, lvl0=15, lvl1=15, aux0=i)], 2, trk_area) for i in range(8)])
    lines = run(big_lease + writes + [m19(16, pr), play(0), "dmg", "cost 0"])
    check("8 CELLS tracks of %s cells of one 255 x 255 glyph: C = %d (past 2^32; its low 32 bits %d, under the cap): refused 12"
          % (sum(lists), C_A1, C_A1 & 0xFFFFFFFF), (dmg([l for l in lines if l.startswith("dmg ")])["refReason"], C_A1 & 0xFFFFFFFF <= BUDGET_CAP),
          (12, True))

# ---- C3 F5: telemetry 41 — the display task's stack margin (its 0xA5 fill), stage 5 only ----
def f5_stack_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    tel = "settings " + control(OP_TELEMETRY, 9).hex()
    def t41(lines):
        out = []
        for l in sends(lines):
            if l.split()[3][8:12] != "fa06": continue
            body = run_vectors._fields(bytes.fromhex(l.split()[3]))[-1][2]
            out.append([v for f, wt, v, raw in run_vectors._fields(body) if f == 41])
        return out
    frame = "msg " + batch_hex(bytes([21]) + rect(0, 0, 8, 8) + bytes([3]))
    def go(flags, used):
        return t41(run(lease + ["settings " + control(OP_FLAGS_SET, flags).hex(), "msg " + kf, f"stackplant {used}", frame, tel]))[-1]
    print("-- C3 F5: telemetry 41 (§7.9's stage 5): the display task reads its own stack's fill at each refresh, EFFECTS only")
    check("EFFECTS armed: field 41 is the bytes still 0xA5 at the stack's bottom (0x800 - 1,500 = 548; 0x800 - 2,000 = 48);"
          " EFFECTS clear: no field 41 (nothing read)",
          [go(FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS, 1500), go(FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS, 2000), go(FLAG_DRAW2 | FLAG_ENGINE, 1500)],
          [[548], [48], []])

# ---- C3 X1 (Damage FIRMWARE.md §6.3's order, C3-decisions R): nothing of C3 is taken with EFFECTS clear — the class ----
def x1_effects_checks(check, kf):
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND | FLAG_EFFECTS
    NOEFF = ALL & ~FLAG_EFFECTS
    A = (10, 10, 20, 8)
    V2 = prog2(track([seg2(FILL, 4, kind=5)], 2, A))                  # a plain version-2 program, at off4 16
    V1 = prog(track([seg(FILL, 4, kind=5)], 2, A))                    # its version-1 twin, at off4 64
    OWNP = prog2(track([seg2(FILL, 4, kind=5)], 2, A), flags=OWN)      # an OWN program, at off4 96
    st = lambda f: lease + ["settings " + control(OP_FLAGS_SET, f).hex(), "msg " + kf, m19(16, V2), m19(64, V1), m19(96, OWNP)]
    disarm = "settings " + control(OP_FLAGS_SET, NOEFF).hex()
    def last_ref(lines): return (rcs(lines)[-1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"])
    print("-- C3 X1: every C3 message, sub, kind and record form with EFFECTS clear")
    got = {}
    got["LIST-RING (27/4)"] = last_ref(run(st(NOEFF) + [M(blring(0, count=5)), "dmg"]))
    got["LIST-RING (27/4), EFFECTS armed"] = last_ref(run(st(ALL) + [M(blring(0, count=5)), "dmg"]))
    got["LIST (27/2), plain"] = last_ref(run(st(NOEFF) + [M(blst(0, count=5)), "dmg"]))
    got["PLAY-AFTER (26/8)"] = last_ref(run(st(NOEFF) + [play_after(1, 0, prog4=96), "dmg"]))
    got["SET with a kind-3 parameter (27/0)"] = last_ref(run(st(NOEFF) + [M(bset(0, ANY, UP, 0, 1, 0, prog4=64, params=((3, 0),) + ((0, 0),) * 3)), "dmg"]))
    got["SET naming a version-2 record"] = last_ref(run(st(NOEFF) + [M(bset(0, ANY, UP, 0, 1, 0, prog4=16)), "dmg"]))
    got["PLAY of a version-2 record"] = last_ref(run(st(NOEFF) + [play(0, prog4=16), "dmg"]))
    got["PLAY of an OWN record"] = last_ref(run(st(NOEFF) + [play(0, prog4=96), "dmg"]))
    got["PLAY of a version-1 record (C2's)"] = last_ref(run(st(NOEFF) + [play(0, prog4=64), "dmg"]))
    bnd = lambda prog4, params=((0, 0),) * 4: [M(bset(0, ANY, UP, 0, 1, 0, prog4=prog4, params=params)), M(blst(0, count=8, shift=0))]
    def fire(setup):
        b = m115s(run(setup + [f"input {ANY} {UP} 0"]))[-1]
        return (b.get(5), b.get(6))
    got["fire of a version-2 record (EFFECTS cleared after its SET)"] = fire(st(ALL) + bnd(16) + [disarm])
    got["fire of an entry with a kind-3 parameter (cleared after its SET)"] = fire(st(ALL) + bnd(64, ((3, 0),) + ((0, 0),) * 3) + [disarm])
    got["fire on a RING list (cleared after its LIST-RING)"] = fire(st(ALL) + [M(bset(0, ANY, UP, 0, 1, 0, prog4=64)), M(blring(0, count=5)), disarm])
    got["COMMIT of a version-2 record"] = last_ref(run(st(NOEFF) + [M(bset(0, ANY, UP, 0, 1, 0, prog4=64)), M(blst(0, count=8)),
                                                                     M(commit_msg(0, 7, 0, 1, prog4=16)), "dmg"]))
    got["RETARGET of a version-2 instance (opened armed, then cleared)"] = last_ref(run(st(ALL) + [play(0, prog4=16), disarm, retarget(0), "dmg"]))
    want = {"LIST-RING (27/4)": (-1, 15), "LIST-RING (27/4), EFFECTS armed": (0, 0), "LIST (27/2), plain": (0, 0),
            "PLAY-AFTER (26/8)": (-1, 15), "SET with a kind-3 parameter (27/0)": (-1, 12), "SET naming a version-2 record": (-1, 5),
            "PLAY of a version-2 record": (-1, 5), "PLAY of an OWN record": (-1, 5), "PLAY of a version-1 record (C2's)": (0, 0),
            "fire of a version-2 record (EFFECTS cleared after its SET)": (2, 5),
            "fire of an entry with a kind-3 parameter (cleared after its SET)": (2, 15),
            "fire on a RING list (cleared after its LIST-RING)": (2, 15), "COMMIT of a version-2 record": (-1, 5),
            "RETARGET of a version-2 instance (opened armed, then cleared)": (-1, 5)}
    for k in want:
        check(f"EFFECTS clear: {k} -> {want[k]}", got[k], want[k])

# ---- C3 X2 (the fix round after V1F; Damage FIRMWARE.md §7.3, §7.12) ----
def x2_budget_box_checks(check, kf):
    """V1F A-1: an OWN program being opened meets by its meeting box in its close pass, and the step budget sums the
    instances drawing after that close pass — so its close set is built with the candidate's owns mark set. X (version 1,
    eight DRAW tracks in rows 200..280, C 5,606,128) draws in slot 0; the OWN candidate's two DRAW-`new` tracks are rows
    0..200 and 280..480 (C 2,818,048; the pair 8,424,176 is over the cap): X meets its meeting box (the whole panel) and
    neither track. Taken, X closed — by a PLAY and by a PLAY-AFTER. Control: X in rows 150..230 meets track 0 itself."""
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    def bigrec(w=640, h=400):                     # one token a run of up to 15 px, the level stepping 1..15
        total, toks, lv = w * h, bytearray(), 1
        while total > 0:
            n = min(15, total); toks.append((n << 4) | lv); total -= n; lv = lv % 15 + 1
        return struct.pack("<HH", w, h) + bytes(toks)
    REC4 = 0x200
    X = lambda y: prog(*[track([seg(DRAW, 4, kind=0, src=REC4, xL=0, y=y, lvl0=15, lvl1=15)], 0, (0, y, 640, 80))] * 8)
    tr = lambda y: track([seg2(DRAW, 4, kind=SRC_NEW, src=0, xL=0, y=y, lvl0=15, lvl1=15, w0=640, w1=320)], BNEW, (0, y, 640, 200))
    CAND = prog2(tr(0), tr(280), flags=OWN)
    def go(y, opener):
        lines = run(arm + [m19(REC4, bigrec()), m19(16, X(y)), m19(128, CAND), play(0, prog4=16, tag=0x1111), "cost 0", opener,
                           "own 0", "own 1", "cost 1", "dmg"])
        own = {int(l.split()[1]): [int(v) for v in l.split()[2:4]] for l in lines if l.startswith("own ")}
        c = [int(l.split()[2]) for l in lines if l.startswith("cost ")]
        return rcs(lines)[-1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"], own[0][0], own[1], c
    print("-- C3 X2 (V1F A-1): the budget's close set at a PLAY or PLAY-AFTER of an OWN program meets by its meeting box")
    for name, opener in (("a PLAY", play(1, prog4=128, tag=0x2222)), ("a PLAY-AFTER (after an empty slot)", play_after(1, 2, prog4=128))):
        check(f"{name} of an OWN program whose meeting box (not a track) meets a drawing X, the pair over the cap: taken, X"
              " closed (rc, reason, X's state, the candidate's state and owns, X's C then the candidate's)",
              go(200, opener), (0, 0, 0, [1, 1], [5606128, 2818048]))
        check(f"control, {name} with X meeting the candidate's track 0 itself: taken, X closed", go(150, opener)[:4], (0, 0, 0, [1, 1]))

def x2_removal_checks(check, kf):
    """V1F B-2.5: three lines removed, the same refusal at the same place — RETARGET's shape on an OWN program with a `new`
    backdrop or a `new` source (12: the OWN test covers both), and a non-first in-place track (12 at the values: the
    "only in-place track" loop meets the track itself)."""
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    A, B = (10, 10, 40, 20), (200, 200, 40, 20)
    def last(cmds):
        lines = run(arm + cmds + ["dmg"])
        return rcs(lines)[-1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"]
    NB = prog2(track([seg2(FILL, 4, kind=5)], BNEW, A), flags=OWN)
    NS = prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=10, xR=10, y=10, lvl0=15, lvl1=15)], 2, A), flags=OWN)
    PC = lambda area, f1=4096: track([seg2(PIECES, 4, kind=0, src=3, xL=0, xR=0, y=0, dxL=4, dxR=4, lvl0=15, lvl1=15, w1=f1,
                                           aux0=0x0101)], NONE, area)
    FL = lambda area: track([seg2(FILL, 4, kind=5)], 2, area)
    print("-- C3 X2 (V1F B-2.5): the removed lines' refusals, unchanged")
    check("RETARGET of an OWN program with a `new` backdrop, and with a `new` source: 12 (RETARGET's shape)",
          [last([m19(16, NB), play(0), retarget(0)]), last([m19(16, NS), play(0), retarget(0)])], [(-1, 12), (-1, 12)])
    check("an in-place track first, a FILL elsewhere: taken; the in-place track second: 12 (the values); a still one (f1 = 0,"
          " no later track meets it) second: 12",
          [last([m19(16, prog2(PC(A), FL(B), flags=OWN)), play(0)]), last([m19(16, prog2(FL(B), PC(A), flags=OWN)), play(0)]),
           last([m19(16, prog2(FL(B), PC(A, 0), flags=OWN)), play(0)])],
          [(0, 0), (-1, 12), (-1, 12)])

# ---- C3 X3 (the fix round after V2F; Damage FIRMWARE.md §7.3, §7.5, §7.14) ----
def x3_stale_rect_checks(check, kf):
    """V2F E-1: a present that left owned rects out of its copy leaves the stale mark set, so the next present goes whole.
    A done owner (no LAND) holds its rect; a phone frame over the rect is published and held (the display task busy);
    then a path that takes no display gate ends the owner — a cache write over its read range (A) or a fresh acquire on
    the settings task (C). The held job is copied without the rect (its snapshot is older than the close) and, before
    the fix, spent the close's stale mark, so the next hinted frame elsewhere refreshed only its own rows and the panel
    kept the owner's last pose. B is the control: the same cache write after the frame was copied. In each case the
    panel equals the shadow in the rect after that hinted frame (the reader's probe, work-V2F-E/scripts/e1_stale_rect.py)."""
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    armf = "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex()
    arm = lease + [armf, "msg " + kf]
    AREA = (101, 100, 39, 21)
    PO = prog2(track([seg2(FILL, 4, kind=9)], 2, AREA), flags=OWN)      # T 4, no LAND: a done owner keeps owning
    run4 = ["tick 1034", "wake", "tick 1068", "wake", "tick 1102", "wake"]
    F1 = "msg " + batch_hex(bytes([21]) + rect(90, 90, 70, 40) + bytes([3]))           # a phone frame over the owned rect
    F2 = "msg " + batch_hex(bytes([21]) + rect(0, 300, 8, 2) + bytes([5]),
                            bytes([24]) + (300).to_bytes(2, "little") + (301).to_bytes(2, "little"))   # hinted, elsewhere
    IN = "%d %d %d %d" % AREA
    def last(lines, w): return [l.split()[1] for l in lines if l.startswith(w + " ")][-1]
    def panel_is_shadow(cmds):
        lines = run(arm + [m19(16, PO), play(0)] + run4 + cmds + [F2, "px " + IN, "ppx " + IN])
        return last(lines, "ppx") == last(lines, "px")
    print("-- C3 X3 (V2F E-1): a present that left owned rects out of its copy leaves the stale mark set")
    check("a done owner ended while a phone frame over its rect is held — by a cache write over its read range, by a fresh"
          " acquire — and, the control, by the same cache write after that frame was copied: after the next hinted frame"
          " elsewhere the panel equals the shadow in the rect, all three",
          [panel_is_shadow(["hold 1", F1, m19(16, PO), "hold 0"]),
           panel_is_shadow([F1, m19(16, PO)]),
           panel_is_shadow(["hold 1", F1, "tick 200000", "settings " + FC_ACQUIRE.hex(), armf, "hold 0"])],
          [True, True, True])

def x3_destroy_checks(check, kf):
    """V2F E-2: the destroy withdraws any pending job, whichever way its gate take went. The display task (priority 45)
    preempts the ui_task (44) and its copy hook does not wait between its first and its last read of the shadow (its one
    wait, the settlement's free on the heap lock, comes after), so a pending job is either not started — withdrawn, it
    copies nothing from the old block — or past its last read of the shadow. With the gate taken and nothing
    pending the line does nothing (`direct_pending` is 0). The host's waiting gate try runs a held job before it takes;
    `gate pending 1` makes it take with the job left held — the gate free with a job pending, which the glasses reach when
    the worker published after its own take ended without the gate and the display task then started another transfer."""
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    LV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15]                # never 14: the stand-in's marker is 14
    paint = "msg " + batch_hex(bytes([21]) + rect(40, 40, 200, 120) + bytes([3]),
                               *[bytes([21]) + rect(60 + 3 * i, 60, 2, 70) + bytes([LV[i % 14]]) for i in range(40)])
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, paint]
    A = (81, 70, 57, 41)
    DN = prog2(track([seg2(DRAW, 4, kind=SRC_NEW, xL=81, y=70, dxL=3, lvl0=15, lvl1=15)], 5, A), flags=OWN)
    away = "msg " + batch_hex(bytes([21]) + rect(400, 400, 10, 10) + bytes([1]))
    hinted = "msg " + batch_hex(bytes([21]) + rect(0, 300, 8, 2) + bytes([5]),
                                bytes([24]) + (300).to_bytes(2, "little") + (301).to_bytes(2, "little"))
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def owns(lines): return [[int(v) for v in l.split()[2:4]] for l in lines if l.startswith("own ")]
    def marked(lines): return any("e" in x[0] for x in val(lines, "fpx"))
    print("-- C3 X3 (V2F E-2): the destroy withdraws any pending job")
    lines = run(arm + [m19(16, DN), play(0), "hold 1", away, "gate pending 1", "destroy", "gate pending 0", "own 0", "hold 0",
                       "fpx 40 40 200 120"])
    check("the gate taken with a job still pending (the display task busy): the job is withdrawn, the owner ends, the stock"
          " destroy runs once; when the display task runs the job's refresh nothing is copied from the old block",
          (int(val(lines, "destroy")[0][0]), owns(lines), marked(lines)), (1, [[0, 0]], False))
    lines = run(arm + [m19(16, DN), play(0), "tick 1034", "wake", "ctxcrc", "destroy", "ctxcrc", "own 0", "create", hinted,
                       "px 0 0 640 480", "fpx 0 0 640 480", "ppx 0 0 640 480"])
    g = [tuple(int(v) for v in x[2].split("/")) for x in val(lines, "ctxcrc")]
    d = val(lines, "destroy")[0]
    check("the gate taken and nothing pending: as before the fix — the gate taken once and given back, the stock destroy"
          " once after the owner has ended; the next frame (hinted) is copied whole from the new block and the panel"
          " equals the shadow",
          (g[1][0] - g[0][0], g[1][1] - g[0][1], int(d[0]), owns(lines), val(lines, "fpx")[0] == val(lines, "px")[0],
           val(lines, "ppx")[0] == val(lines, "px")[0]),
          (1, 1, 1, [[0, 0]], True, True))

def x3_window_checks(check, kf):
    """V2F F-6: damage_fast_keep's own window line is removed; the walk's check (aux0 + aux1 against the record's height,
    damage_motion_walk_as) refuses a window past its record (5) on every path that keeps — a PLAY, a PLAY-AFTER, a fire,
    a COMMIT — and a RETARGET's check walks before its apply re-keeps."""
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_BIND | FLAG_EFFECTS
    REC4 = 0x80
    REC = struct.pack("<HH", 8, 6) + rle1([(i * 3) % 16 for i in range(48)])
    A = (10, 10, 60, 40)
    D = lambda **kw: prog2(track([seg2(DRAW, 4, src=REC4, xL=12, y=12, lvl0=15, lvl1=15, **kw)], 2, A))
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf, m19(REC4, REC)]
    def last_ref(lines): return (rcs(lines)[-1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"])
    def fire(prg):
        b = m115s(run(arm + [m19(16, prg), M(bset(0, ANY, UP, 0, 1, 0, prog4=16)), M(blst(0, count=8, shift=0)),
                             f"input {ANY} {UP} 0"]))[-1]
        return (b.get(5), b.get(6))
    BAD, GOOD = D(aux0=3, aux1=4), D(aux0=2, aux1=4)                    # 3 + 4 past the 6 rows; 2 + 4 inside
    got = [last_ref(run(arm + [m19(16, BAD), play(0), "dmg"])),
           last_ref(run(arm + [m19(64, BAD), play_after(1, 0, prog4=64), "dmg"])),
           fire(BAD),
           last_ref(run(arm + [m19(16, GOOD), M(bset(0, ANY, UP, 0, 1, 0, prog4=16)), M(blst(0, count=8)), m19(64, BAD),
                               M(commit_msg(0, 7, 0, 1, prog4=64)), "dmg"])),
           last_ref(run(arm + [m19(16, D(aux0=1, aux1=4, pref0=pref(16, 0))), play(0, P=(1, 0, 0, 0)),
                               retarget(0, P=(3, 0, 0, 0)), "dmg"]))]
    print("-- C3 X3 (V2F F-6): a window past its record, refused by the walk's own check on every path")
    check("a window past its record (aux0 3, aux1 4 of 6 rows) is 5 at a PLAY, a PLAY-AFTER, a fire (outcome 2), a COMMIT"
          " and a RETARGET whose new P moves it there", got, [(-1, 5), (-1, 5), (2, 5), (-1, 5), (-1, 5)])
    got = [last_ref(run(arm + [m19(16, GOOD), play(0), "dmg"])), fire(GOOD)]
    check("the control: a window inside it (2 + 4 of 6) is taken at a PLAY and a fire", got, [(0, 0), (0, 0)])

def x3_fastkeep_checks(check, kf):
    """The sweep (C3 X3, the first whole default sweep on C3): on the fast path the record a DRAW names is validated by
    damage_fast_keep alone (damage_motion_name_record runs only on C2's path), and its three checks had no row before
    func_range skipped the forward declaration — none was pinned. A version-2 DRAW (always the fast path) of: a record
    whose header starts at the cache's end, with a well-formed record planted past the end (`cachetail`: the read is
    what the bound stops); a record 0 wide, 0 tall, 641 wide (past the 320-B row buffer a scaled draw decodes a row
    into) or 2,049 tall; a stream holding fewer pixels than w·h; a token running past the pixels. Each is 5 at the
    PLAY; the control taken."""
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    A = (10, 10, 60, 40)
    D = lambda src4: prog2(track([seg2(DRAW, 4, src=src4, xL=12, y=12, lvl0=15, lvl1=15)], 2, A))
    def rec(w, h, pix=None):
        return struct.pack("<HH", w, h) + rle1(pix if pix is not None else [(i * 5) % 16 for i in range(w * h)])
    def last_ref(lines): return (rcs(lines)[-1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"])
    def plays(r):
        return last_ref(run(arm + [m19(0x80, r), m19(16, D(0x80)), play(0), "dmg"]))
    print("-- C3 X3 (the sweep): the fast path's own record checks (damage_fast_keep)")
    # the cache is 64 KiB (no op 5): byte 65,536 is its end; past it `cachetail` plants an 8 x 1 record
    end = last_ref(run(arm + [m19(16, D(16384)), "cachetail 0 " + rec(8, 1).hex(), play(0), "dmg"]))
    check("a version-2 DRAW of a record whose header starts at the cache's end is 5, whatever lies past the end",
          end, (-1, 5))
    check("a version-2 DRAW of a record 0 wide, 0 tall, 641 wide or 2,049 tall is 5; 640 x 1 and 1 x 2,048 taken",
          [plays(struct.pack("<HH", 0, 4)), plays(struct.pack("<HH", 4, 0)), plays(rec(641, 1)), plays(rec(1, 2049)),
           plays(rec(640, 1)), plays(rec(1, 2048))], [(-1, 5)] * 4 + [(0, 0)] * 2)
    short = struct.pack("<HH", 8, 2) + rle1([3] * 8)                   # 16 pixels named, 8 given
    over = struct.pack("<HH", 8, 2) + rle1([3] * 8) + bytes([4, 20])   # the second row's token counts 20
    check("a version-2 DRAW of a stream holding fewer pixels than w x h, or with a token past the pixels, is 5; the whole"
          " stream taken", [plays(short), plays(over), plays(rec(8, 2))], [(-1, 5), (-1, 5), (0, 0)])

def fx_fastkeep_past_end_checks(check, kf):
    """The focused read FX (C3-FX-review.md, the sweep's rows): damage_fast_keep's bound is `off > size || size - off < 4`.
    X3's `cachetail` pin puts the record's header AT the cache's end, where only the second clause refuses. PAST the end
    (off4 16,385: byte 65,540 against the 64-KiB cache, no op 5) `size - off` wraps, so only the first clause refuses; an
    8 x 1 record is planted 4 bytes past the end, where the read would land. 5 at the PLAY."""
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf]
    D = prog2(track([seg2(DRAW, 4, src=16385, xL=12, y=12, lvl0=15, lvl1=15)], 2, (10, 10, 60, 40)))
    planted = struct.pack("<HH", 8, 1) + rle1([(i * 5) % 16 for i in range(8)])
    lines = run(arm + [m19(16, D), "cachetail 4 " + planted.hex(), play(0), "dmg"])
    print("-- C3 FX: the fast path's record bound past the cache's end (damage_fast_keep, the first clause)")
    check("a version-2 DRAW of a record whose offset lies past the cache's end is 5, whatever lies there",
          (rcs(lines)[-1], dmg([l for l in lines if l.startswith("dmg ")])["refReason"]), (-1, 5))

def fx_after_close_hint_checks(check, kf):
    """The focused read FX: a PLAY-AFTER whose own present draws nothing (its out half X drawing, so its t0 lies ahead)
    closes a done owner Z that meets its box and reaches past its owned rect, in a batch whose mode-24 hint lies
    elsewhere; a phone frame came between Z's last step and the batch. After that present the panel equals the shadow
    over Z's part outside the in half's rect: the batch's refresh went whole. Two marks each make it whole — the close's
    own stale mark, and E-1's `LAST || nown` left standing by the frame before, which carried X's and Z's rects — so
    `stale-play-closes` alone is equivalent here; watched to fail with both taken out (C3-FX-review.md)."""
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    AX, AIN, AZ = (100, 100, 40, 20), (100, 100, 70, 20), (150, 100, 40, 20)
    X = prog2(track([seg2(FILL, 6, kind=9)], 9, AX), flags=OWN)              # the out half: T 6, off4 16
    IN = prog2(track([seg2(FILL, 2, kind=12)], 12, AIN), flags=OWN)          # the in half: T 2, off4 64
    Z = prog2(track([seg2(FILL, 2, kind=7)], 7, AZ), flags=OWN)              # T 2, no LAND: done and owning, off4 96
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf,
                   m19(16, X), m19(64, IN), m19(96, Z)]
    pa = bytes([26, 8, 1, 34]) + struct.pack("<HHB", 64, 0x2222, 0) + struct.pack("<4h", 0, 0, 0, 0)
    hinted = "msg " + batch_hex(pa, bytes([21]) + rect(0, 300, 8, 2) + bytes([5]),
                                bytes([24]) + (300).to_bytes(2, "little") + (301).to_bytes(2, "little"))
    frame = "msg " + batch_hex(bytes([21]) + rect(400, 400, 10, 10) + bytes([1]))
    OUT = "%d %d %d %d" % (170, 100, 20, 20)
    def last(lines, w): return [l.split()[1] for l in lines if l.startswith(w + " ")][-1]
    def states(lines): return [int(l.split()[2]) for l in lines if l.startswith("inst ")]
    lines = run(arm + [play(0, prog4=16), "tick 1001", play(2, prog4=96, tag=0x3333), "tick 1034", "wake", "tick 1035",
                       "wake", "tick 1068", "wake", "tick 1069", frame, "tick 1070", hinted, "inst 0", "inst 1", "inst 2",
                       "px " + OUT, "ppx " + OUT])
    print("-- C3 FX: a PLAY-AFTER's present that draws nothing and closes an owner, its batch hinted elsewhere")
    check("X drawing, the in half waiting, Z closed by the PLAY-AFTER's close pass; the panel equals the shadow over Z's"
          " part outside the in half's rect", (states(lines), last(lines, "ppx") == last(lines, "px")), ([1, 1, 0], True))

# ---- C3 F1 (Damage FIRMWARE.md §7.3): the first risk — the copy every phone frame goes through, with no owner open ----
# Written on C2's tree before any of C3's owning instance was built (the build spec's F1, the lead's brief: "with no
# owning instance open that path must stay byte-for-byte C2's"). Two things are pinned per present: with nothing open
# the framebuffer equals the shadow over the whole panel (FB CRC = SHADOW CRC), and every present's framebuffer CRC —
# instances open or not — equals the one C2's tree gave (OWNFREE_GOLD, recorded from c2 at 785605d by this script).
# It fails when anything is left out of the copy with no owner (a stale owned rect from an earlier job, a rect count
# not cleared, a nibble lost at an odd edge), or when a non-owning instance's step lands differently.
OWNFREE_GOLD = {"R": ['ee527fda', 'fcdc7856', 'bf2c659c', 'bf2c659c', '77897b59', '77897b59', '6e9b33a7', '6e9b33a7', 'd8b0e9f5', '529c0991', '529c0991', '2ce28607', '2ce28607', '2ce28607', '2ce28607', '2ce28607', '73fd7e91', '73fd7e91', '73fd7e91', 'ee527fda'],
                "L": ['ee527fda', 'fcdc7856', 'bf2c659c', 'bf2c659c', '77897b59', '77897b59', '6e9b33a7', '6e9b33a7', 'd8b0e9f5', '529c0991', '529c0991', '2ce28607', '2ce28607', '2ce28607', '2ce28607', '2ce28607', '73fd7e91', '73fd7e91', '73fd7e91', 'ee527fda']}
def ownfree_checks(check, kf):
    REC = bytes([8, 0, 4, 0, 0xFF, 0xFF, 0x2F])
    P1 = prog(track([seg(FILL, 4, kind=5)], 2, (10, 10, 20, 8)),
              track([seg(DRAW, 8, src=4, xL=12, y=11, dxL=4, lvl0=15, lvl1=15)], NONE, (12, 11, 16, 6)))
    odd = "msg " + batch_hex(bytes([21]) + rect(3, 5, 17, 9) + bytes([7]), bytes([21]) + rect(101, 0, 1, 480) + bytes([2]),
                             bytes([21]) + rect(0, 479, 640, 1) + bytes([9]), bytes([21]) + rect(639, 0, 1, 480) + bytes([11]))
    elsewhere = "msg " + batch_hex(bytes([21]) + rect(301, 301, 9, 3) + bytes([3]))
    hinted = "msg " + batch_hex(bytes([21]) + rect(1, 0, 7, 2) + bytes([4]), bytes([24, 0, 0, 1, 0]))
    def crcs(lines): return [tuple(l.split()[1:3]) for l in lines if l.startswith("crc ")]
    got, alike = {}, {}
    for lens in "RL":
        cmds = [f"lens {lens}", "tick 1000", "settings " + FC_ACQUIRE.hex(),
                "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE).hex(), "msg " + kf, "crc", odd, "crc", hinted, "crc",
                m19(4, REC), m19(16, P1), "crc", play(0), "crc"]
        for j in range(1, 9):
            cmds += [f"tick {1000 + 34 * j}", "wake", "crc"]
            if j in (3, 6): cmds += [elsewhere, "crc"]
        cmds += [close(0xFF), "crc", odd, "crc", hinted, "crc", "refresh", "crc", "msg " + kf, "crc"]
        c = crcs(run(cmds))
        got[lens] = [f for _, f in c]
        # no instance open: the present right after the keyframe, the odd fills, the hint, the two cache writes, and every
        # present after the CLOSE (the stock `refresh` leaves the framebuffer alone while the lease holds: it is the
        # preserve path with nothing drawing)
        idle = [0, 1, 2, 3] + list(range(len(c) - 5, len(c)))
        alike[lens] = all(c[i][0] == c[i][1] for i in idle)
    check("C3 F1, the first risk: with no instance open every present's framebuffer equals the shadow over the whole panel,"
          " both lenses", alike, {"R": True, "L": True})
    # C3 F1 (added with the owner, same class): after owners existed — one landed, one closed by a CLOSE, one by a cache
    # write, one by the stock path — with nothing open every present's framebuffer equals the shadow again, both lenses
    AREA = (101, 100, 39, 21)
    PO = prog2(track([seg2(FILL, 4, kind=9)], 2, AREA), flags=OWN)
    PL = prog2(track([seg2(FILL, 2, kind=9)], 2, (3, 5, 40, 9)), flags=OWN | LAND)
    after = {}
    for lens in "RL":
        cmds = [f"lens {lens}", "tick 1000", "settings " + FC_ACQUIRE.hex(),
                "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf,
                m19(16, PO), m19(64, PL), play(0), play(1, prog4=64), "tick 1034", odd, "crc", close(0), "crc", odd, "crc",
                play(0), elsewhere, m19(16, PO), hinted, "crc", play(0, prog4=16), "fb 0", odd, "fb 1", odd, "crc",
                close(0xFF), elsewhere, "crc", "refresh", "crc"]
        c = crcs(run(cmds))
        after[lens] = [a == b for a, b in c[1:]]
    check("C3 F1, the first risk after owners: with every owner ended (LAND, CLOSE, a cache write, the stock path) every"
          " present's framebuffer equals the shadow, both lenses (a cache write's close takes effect at the next present)",
          after, {"R": [True] * 6, "L": [True] * 6})
    if OWNFREE_GOLD is None:
        print("  note  OWNFREE_GOLD = " + repr(got))
    else:
        check("C3 F1, the first risk: every present's framebuffer CRC equals C2's (c2 at 785605d), a non-owning instance open"
              " or not, both lenses", got, OWNFREE_GOLD)

# ---- C4 F1 (Damage FIRMWARE.md §8.8): the tighter glyph walk — C3's pixels, the rows above the clip passed by count ----
def c4_walk_checks(check, kf):
    print("-- C4 F1: the tighter glyph walk against C3's (the host differential), and its count pin")
    lines = run(["glyphrand 1 20000", "glyphrand 1001 20000"])
    d = [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("glyphrand ")]
    check("the walk's random differential against C3's walk: 2 x 20,000 random glyphs (v1 and v2 sizes; streams short of"
          " w x h, past it, cut and followed by random bytes; clips, the whole panel, empty clips; offsets on every side;"
          " random LUTs): no byte differs", [x[1] for x in d], [0, 0])
    print("  note  glyphrand cases v2-sized %s, with rows above the clip %s, with rows at or below its bottom %s" % (
          [x[3] for x in d], [x[4] for x in d], [x[5] for x in d]))
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    arm = lease + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf]
    # a 5 x 12 glyph, one token a row (each row one level, its neighbours' differ): a row is one run piece
    G = bytes([5, 12]) + rle1([(r % 15) + 1 for r in range(12) for _ in range(5)])
    F, AL = 12288 // 4, 12544 // 4
    setup = [m19(12800 // 4, G), m19(F, _font({65: 12800 // 4})), m19(AL, _alpha([32])),
             m19(5888 // 4, struct.pack("<HHH", 1, 0, 6000 // 4) + bytes(2))]
    A = (40, 40, 96, 48)                                                        # rows 40..87
    def pieces(by):
        L = _cells([(50, by, 5, 12, F, 65, 65, 0xFF, 15)], AL, 0)
        pr = prog2(track([seg2(GLYPHS, 2, kind=0, src=5888 // 4, lvl0=15, lvl1=15)], 3, A))
        lines = run(arm + setup + [m19(6000 // 4, L), m19(16, pr), "glyphpieces", "tick 1000", play(0), "tick 1034", "wake",
                                    "tick 1068", "wake", "glyphpieces"])
        return rcs(lines)[-1], int([l for l in lines if l.startswith("glyphpieces ")][-1].split()[1])
    got = {by: pieces(by) for by in (50, 35, 28, 20, 80, 88, 100)}
    D = got[50][1] // 12
    print("  note  glyph draws in each run %d; run pieces visited by the glyph's top row 50, 35, 28, 20, 80, 88, 100: %s" % (
          D, [got[b][1] for b in (50, 35, 28, 20, 80, 88, 100)]))
    check("the count pin: a 12-row glyph (one piece a row) visits a piece for each row it draws inside the area and none"
          " other — all 12 inside; 7 with 5 rows above the area's top (rows above passed by a pixel count); none wholly above"
          " (rows 28..39 and 20..31); 8 with 4 rows at or below the area's bottom (the early stop); none wholly below",
          (D >= 1, got[50][1] % 12, [got[b] for b in (35, 28, 20, 80, 88, 100)]),
          (True, 0, [(0, 7 * D), (0, 0), (0, 0), (0, 8 * D), (0, 0), (0, 0)]))

# ---- C4 F1 (Damage FIRMWARE.md §8.4, §8.5): ROWS — a model of the row table, the row record and the draw, written from
# the text; the walk's refusals one a case; the read range; the budget term; the cull's count ----
def _rt(entries, pitch, flags=0, a4=0xFFFF, z=0, n=None):
    """a row table: n u16 · pitch s16 · alphabet off4 u16 · flags u8 · 0 u8 · off4[n] u16, padded to 4 B"""
    b = struct.pack("<HhHBB", len(entries) if n is None else n, pitch, a4, flags, z) + struct.pack(f"<{len(entries)}H", *entries)
    return b + bytes((-len(b)) % 4)
def _ritem(it):
    if it[0] == "run":
        _, L, f4, x, y, gl = it[:6]
        z = it[6] if len(it) > 6 else 0
        return struct.pack("<BBHhhBB", 1, L, f4, x, y, len(gl), z) + b"".join(struct.pack("<Bb", c, a) for c, a in gl)
    if it[0] == "piece":
        _, L, r4, x, y = it; return struct.pack("<BBHhh", 2, L, r4, x, y)
    _, L, x, y, w, h = it[:6]
    return struct.pack("<BBhhHBB", 3, L, x, y, w, h, it[6] if len(it) > 6 else 0)
def _rrec(top, h, items, extra=b"", ln=None):
    body = b"".join(_ritem(i) for i in items) + extra
    b = struct.pack("<HbB", 4 + len(body) if ln is None else ln, top, h) + body
    return b + bytes((-len(b)) % 4)

def rows_model(base, area, X, Y, lvl, n, pitch, ring, entries, aux0, m, recs, pieces, two_stage=True,
               role=0, N=0, seed=0, steps=1, step=0, alpha=(), box=False):
    """§8.4-§8.5's draw at one step on one lens: recs maps an entry's off4 to (top, h, items), pieces a PIECE's off4 to
    (w, h, pixels); the glyphs are GLYPHS_DEF's. C4 F2, the roles: role 1 or 2 with N noise steps of `steps`, the seed (h0,
    the tag mixed in by the caller), local step `step`, the alphabet's codes and `box`. C4 F2X (§8.5 as C0R wrote it): the
    key is the place, κ = (i << 16) | j with i the band's index in the segment (never the table row q), and one schedule
    runs in two halves split at h = s + ⌈N/2⌉ — role 1 its code for t < s, the noise for s <= t < h, nothing after; role 2
    nothing for t < h, the noise for h <= t < s + N, its code after; `box` for t < h. Returns (the picture, the rows past
    the cull)."""
    l, t, w, h = area
    out, painted = dict(base), 0
    def put(x, y, v):
        if l <= x < l + w and t <= y < t + h: out[(x, y)] = v
    for i in range(m):
        r = aux0 + i
        if ring: q = r % n
        elif 0 <= r < n: q = r
        else: continue
        top, bh, items = recs[entries[q]]
        oy = Y + i * pitch
        if oy + top >= t + h or oy + top + bh <= t: continue
        painted += 1
        j = 0
        for it in items:
            L = it[1]
            if role == 1 and it[0] != "run": continue                      # role 1 draws no PIECE or FILL
            if it[0] == "fill":
                _, _, x, y, fw, fh = it[:6]
                for yy in range(max(oy + y, t), min(oy + y + fh, t + h)):
                    for xx in range(max(X + x, l), min(X + x + fw, l + w)): out[(xx, yy)] = L * lvl // 15
                continue
            lut = [((s * L) // 15) * lvl // 15 if two_stage else s * (L * lvl // 15) // 15 for s in range(16)]
            if it[0] == "piece":
                _, _, r4, x, y = it
                pw, ph, pix = pieces[r4]
                for k, v in enumerate(pix):
                    if v: put(X + x + k % pw, oy + y + k // pw, lut[v])
                continue
            _, _, f4, x, y, gl = it[:6]
            p = x
            for c, adv in gl:
                show = c
                if role and c not in (0, 32):                              # κ = (i << 16) | j, the place; s = 1 + H2 mod (n - N)
                    kap = (i << 16) | j
                    s = 1 + H2(seed, kap) % (steps - N)
                    sp = s + (N + 1) // 2                                  # h: role 1 takes ⌈N/2⌉ noise steps, role 2 ⌊N/2⌋
                    if box and step < sp and adv > 0:                      # by phase: a noise 32 keeps its box
                        for yy in range(oy + top, oy + top + bh):
                            for xx in range(X + p, X + p + adv): put(xx, yy, 0)
                    noise = lambda: alpha[H3(seed, kap, step) % len(alpha)]
                    if role == 1: show = c if step < s else noise() if step < sp else 0
                    else: show = 0 if step < sp else noise() if step < s + N else c
                if show not in (0, 32):
                    gw, gh = GLYPHS_DEF[show]
                    for k, v in enumerate(glyph_pixels(show)):
                        if v: put(X + p + k % gw, oy + y + k // gw, lut[v])
                p += adv
                j += 1
    return out, painted

def rows_term(n, ring, entries, aux0, m, recs, pieces, Wa, Ha, alpha=(), box=False):
    """§8.5's GLYPHS ROWS term: Σ over the rows named (each time named; the cull not counted) of 64 + its items'. C4 F2:
    `alpha` (roles 1 and 2 with N >= 1) joins each code's Lg and g; `box` adds min(max(adv, 0), Wa)·min(h, Ha) + 372 a code
    other than 0 and 32, h the band"""
    aL = max([len(rle1(glyph_pixels(a))) for a in alpha if a != 32], default=0)
    aG = max([GLYPHS_DEF[a][0] * GLYPHS_DEF[a][1] for a in alpha if a != 32], default=0)
    s = 0
    for i in range(m):
        r = aux0 + i
        if ring: q = r % n
        elif 0 <= r < n: q = r
        else: continue
        s += 64
        for it in recs[entries[q]][2]:
            if it[0] == "fill": s += min(it[4], Wa) * min(it[5], Ha) + 64
            elif it[0] == "piece":
                pw, ph, pix = pieces[it[2]]
                s += 16 * len(rle1(pix)) + 10 * pw * ph + 64
            else:
                bh = recs[entries[q]][1]
                s += 64 + sum(16 * max(len(rle1(glyph_pixels(c))), aL) + 10 * max(GLYPHS_DEF[c][0] * GLYPHS_DEF[c][1], aG) + 64
                              + ((min(max(a, 0), Wa) * min(bh, Ha) + 372) if box else 0)
                              for c, a in it[5] if c not in (0, 32))
    return s

def c4_rows_checks(check, kf):
    import random
    print("-- C4 F1: ROWS (GLYPHS kind 2) against §8.4-§8.5's text: the rows, the pitch, the items in record order, the pen,"
          " the two-stage LUT, the cull, RING and plain ends, the walk's refusals, the read range, the budget term")
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex()]
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    writes, F4, AA, AB = glyphs_setup()
    arm = lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf] + writes
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    def costs(lines): return [int(l.split()[2]) for l in lines if l.startswith("cost ")]
    RT4 = 20480 // 4
    REC4 = [(21504 + 192 * q) // 4 for q in range(16)]
    P4, P4B = 28672 // 4, 29696 // 4
    PW, PH = 9, 7
    PPIX = [((x * 5 + y * 3) % 16) if (x * y + x) % 3 else 0 for y in range(PH) for x in range(PW)]
    PW2, PH2 = 6, 4
    PPIX2 = [(x + 2 * y + 1) % 16 for y in range(PH2) for x in range(PW2)]
    pieces = {P4: (PW, PH, PPIX), P4B: (PW2, PH2, PPIX2)}
    pw = [m19(P4, struct.pack("<HH", PW, PH) + rle1(PPIX)), m19(P4B, struct.pack("<HH", PW2, PH2) + rle1(PPIX2))]
    GL = [65, 66, 67, 68, 69, 70]
    rnd = random.Random(0xC4F1)
    def rand_run(L, y=1):
        gl = [(rnd.choice(GL + [32, 0]), rnd.choice((6, 7, 8, 5, -2))) for _ in range(rnd.randint(3, 9))]
        return ("run", L, F4, rnd.randint(-4, 6), y, gl)
    recs = {}
    for q in range(8):
        items = [rand_run(rnd.choice((15, 12, 9, 6, 3)))]
        if q % 3 == 1: items.append(("fill", rnd.choice((4, 11)), rnd.randint(0, 30), 2, rnd.randint(3, 20), 5))
        if q % 3 == 2: items.insert(0, ("piece", rnd.choice((15, 8)), P4, rnd.randint(10, 40), 0))
        if q % 4 == 3: items.append(rand_run(13, 2))
        recs[REC4[q]] = (-1, 11, items)
    recw = [m19(REC4[q], _rrec(*recs[REC4[q]])) for q in range(8)]
    def setup(n, pitch, ring=0, ents=None, extra=()):
        e = REC4[:n] if ents is None else ents
        return arm + pw + recw + [m19(RT4, _rt(e, pitch, flags=ring))] + list(extra), e
    def ROWS(steps, aux0, m, role=0, back=3, area=(40, 40, 200, 60), areaR=None, flags=0, **kw):
        sd = dict(kind=2, src=RT4, lvl0=15, lvl1=15, aux0=aux0 & 0xFFFF, aux1=m | (role << 8))
        sd.update(kw)
        return prog2(track([seg2(GLYPHS, steps, **sd)], back, area, areaR=areaR), flags=flags)
    def steps_of(cmds, pr, n, area):
        rd = "fpx %d %d %d %d" % area
        lines = run(cmds + [m19(16, pr), "rowspainted", "tick 1000", play(0), "rowspainted", rd] +
                    [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", "rowspainted", rd)] + ["cost 0", "dmg"])
        return lines, [x[0] for x in val(lines, "fpx")]

    # the plain table, a per-lens track (its right lens), offsets and the level eased, steps 1..n against the model
    n, A, AR = 6, (40, 40, 200, 60), (50, 40, 200, 60)                       # a lens's area: same size and rows
    cmds, ents = setup(6, 14)
    pr = ROWS(n, 1, 4, back=3, area=A, areaR=AR, xL=30, xR=44, y=38, dxL=-12, dxR=10, dy=6, lvl0=15, lvl1=7, ease=1)
    lines, pics = steps_of(cmds, pr, n, AR)
    want, wantp = [], []
    for k in range(1, n + 1):
        E = _E(1, n, k)
        base = {(AR[0] + c, AR[1] + r): 3 for r in range(AR[3]) for c in range(AR[2])}
        o, pnt = rows_model(base, AR, 44 + _mul12(10, E), 38 + _mul12(6, E), 15 + _mul12(7 - 15, E), 6, 14, 0, ents, 1, 4, recs, pieces)
        want.append(flat(o, AR)); wantp.append(pnt)
    check("ROWS on a plain table: rows 1..4 of 6 at pitch 14, RUNs (codes 0 and 32, negative advances), PIECEs and FILLs in"
          " record order, on a per-lens track's right lens (xR, dxR), the offsets and the level (15 -> 7) eased: steps 1..6"
          " equal the text's draw", (rcs(lines)[-1], pics == want), (0, True))
    print("  note  plain: distinct pictures %d; pixels not the backdrop at each step %s" % (len(set(want)), [sum(ch != "3" for ch in w) for w in want]))
    term = rows_term(6, 0, ents, 1, 4, recs, pieces, 200, 60)
    check("its kept cost C is 1,024 + the backdrop's A (the larger lens's area) + the ROWS term (§8.5: 64 a row named, a RUN"
          " 64 + Σ (16·Lg + 10·w·h + 64) over its codes other than 0 and 32, a PIECE 16·L + 10·w·h + 64, a FILL"
          " min(w, Wa)·min(h, Ha) + 64)", costs(lines), [1024 + 200 * 60 + term])

    print("-- C4 F1: ROWS' ends — a plain row past either end names nothing; a RING table wraps (Euclidean); m > n on RING;"
          " aux0 from a parameter (pref 16) read as s16")
    res, exp = [], []
    for ring, aux0, m, par in ((0, -1, 3, None), (0, 5, 3, None), (1, -1, 3, None), (1, 5, 3, None), (1, -3, 14, None),
                               (0, 4, 4, None), (1, 0, 3, -2), (0, 0, 3, -2)):
        cmds, ents = setup(6, 9, ring=ring)
        kw = dict(xL=48, y=42)
        if par is not None: kw["pref0"] = pref(16, 1)
        pr = ROWS(2, aux0 if par is None else 0, m, area=(40, 40, 200, 150), **kw)
        P = (0, par if par is not None else 0, 0, 0)
        rd = "fpx 40 40 200 150"
        lines = run(cmds + [m19(16, pr), "tick 1000", play(0, P=P), "tick 1034", "wake", rd, "cost 0"])
        a0 = aux0 if par is None else par
        base = {(40 + c, 40 + r): 3 for r in range(150) for c in range(200)}
        o, _ = rows_model(base, (40, 40, 200, 150), 48, 42, 15, 6, 9, ring, ents, a0, m, recs, pieces)
        res.append((rcs(lines)[-1], val(lines, "fpx")[-1][0] == flat(o, (40, 40, 200, 150)), costs(lines)[0]))
        exp.append((0, True, 1024 + 200 * 150 + rows_term(6, ring, ents, a0, m, recs, pieces, 200, 150)))
    check("plain aux0 -1 and 5 (n 6: rows past each end draw nothing and cost nothing), RING aux0 -1 and 5 (they wrap), RING"
          " m 14 > n 6 from -3 (each row drawn and counted at each place it is named), plain rows 4..7, and aux0 = -2 from a"
          " PLAY parameter through pref 16 on RING and plain: pixels at step 2 and C equal the text's", res, exp)

    st = [("fill", 5, 0, 0, 500, 100)]
    cmds = arm + [m19(REC4[15], _rrec(0, 120, st)), m19(RT4, _rt([REC4[15]], 0))]
    lines = run(cmds + [m19(16, ROWS(2, 0, 1, xL=40, y=40)), "tick 1000", play(0), "cost 0"])
    check("a FILL wider and taller than the area counts min(w, Wa)·min(h, Ha) + 64 (500 x 100 on 200 x 60)",
          (rcs(lines)[-1], costs(lines)), (0, [1024 + 200 * 60 + 64 + 200 * 60 + 64]))

    print("-- C4 F1: the cull — a row whose band misses the area is skipped before any other work (its count; no pixel changes)")
    res, exp, rps = [], [], {}
    for y in (40, 31, 20, 70, 85, -200, 200):
        cmds, ents = setup(6, 12)
        pr = ROWS(3, 0, 6, area=(40, 40, 200, 50), xL=46, y=y)
        lines, pics = steps_of(cmds, pr, 3, (40, 40, 200, 50))
        rps[y] = [int(x[0]) for x in val(lines, "rowspainted")][1:]
        base = {(40 + c, 40 + r): 3 for r in range(50) for c in range(200)}
        o, pnt = rows_model(base, (40, 40, 200, 50), 46, y, 15, 6, 12, 0, ents, 0, 6, recs, pieces)
        res.append((y, rcs(lines)[-1], all(p == flat(o, (40, 40, 200, 50)) for p in pics), pnt))
    ref_y, ref_p = 40, [r[3] for r in res if r[0] == 40][0]
    check("rows at y 40, 31, 20, 70, 85, -200 and 200 (6 bands of 11 rows at pitch 12; the area's rows 40..89): every step's"
          " pixels equal the text's; in every message the rows past the cull are the paints times the rows whose band meets"
          " the area (the model's count)", ([(r[1], r[2]) for r in res], [[v * ref_p for v in rps[r[0]]] == [v * r[3] for v in rps[ref_y]] for r in res],
          ref_p > 0 and all(v > 0 for v in rps[ref_y])), ([(0, True)] * 7, [True] * 7, True))
    print("  note  cull: rows meeting the area for y 40, 31, 20, 70, 85, -200, 200: %s; rows past the cull a message at y 40: %s" % (
          [r[3] for r in res], rps[ref_y]))

    print("-- C4 F1: the two-stage LUT ⌊⌊s·L/15⌋·lvl(t)/15⌋ at L 1, 3, 8, 12, 15 with lvl(t) eased (a one-stage LUT differs)")
    lrecs = dict(recs)
    for q, L in enumerate((1, 3, 8, 12, 15)):
        lrecs[REC4[q]] = (0, 9, [("run", L, F4, 0, 0, [(c, 8) for c in GL]), ("piece", L, P4, 50, 1), ("fill", L, 64, 0, 3, 2)])
    cmds = arm + pw + [m19(REC4[q], _rrec(*lrecs[REC4[q]])) for q in range(5)] + [m19(RT4, _rt(REC4[:5], 10))]
    n = 7
    pr = ROWS(n, 0, 5, area=(40, 40, 120, 60), xL=40, y=40, lvl0=15, lvl1=1, ease=1)
    lines, pics = steps_of(cmds, pr, n, (40, 40, 120, 60))
    want, one = [], []
    for k in range(1, n + 1):
        E = _E(1, n, k); lv = 15 + _mul12(1 - 15, E)
        base = {(40 + c, 40 + r): 3 for r in range(60) for c in range(120)}
        want.append(flat(rows_model(base, (40, 40, 120, 60), 40, 40, lv, 5, 10, 0, REC4[:5], 0, 5, lrecs, pieces)[0], (40, 40, 120, 60)))
        one.append(flat(rows_model(base, (40, 40, 120, 60), 40, 40, lv, 5, 10, 0, REC4[:5], 0, 5, lrecs, pieces, two_stage=False)[0],
                        (40, 40, 120, 60)))
    check("RUNs, PIECEs and FILLs at L 1, 3, 8, 12, 15, the level eased 15 -> 1 (ease 1): steps 1..7 equal the two-stage LUT"
          " and the FILL's ⌊L·lvl(t)/15⌋ (and the one-stage model differs at %d steps)" % sum(a != b for a, b in zip(want, one)),
          (rcs(lines)[-1], pics == want, sum(a != b for a, b in zip(want, one)) > 0), (0, True, True))

    print("-- C4 F1: ROWS against the same rows painted into one picture (⌊s·L/15⌋) and DRAWn, over a level-0 backdrop (§8.5)")
    PA = (60, 50, 160, 40)
    base0 = {(PA[0] + c, PA[1] + r): 0 for r in range(PA[3]) for c in range(PA[2])}
    pic, _ = rows_model(base0, PA, PA[0], PA[1], 15, 6, 12, 0, REC4[:6], 0, 3, recs, pieces)
    pix = [pic[(PA[0] + c, PA[1] + r)] for r in range(PA[3]) for c in range(PA[2])]
    PIC4 = 32768 // 4
    cmds, ents = setup(6, 12, extra=[m19(PIC4, struct.pack("<HH", PA[2], PA[3]) + rle1(pix))])
    n = 6
    crcs = []
    for pr in (ROWS(n, 0, 3, back=0, area=PA, xL=PA[0], y=PA[1], lvl0=15, lvl1=4, ease=1),
               prog2(track([seg2(DRAW, n, src=PIC4, xL=PA[0], y=PA[1], lvl0=15, lvl1=4, ease=1)], 0, PA))):
        lines = run(cmds + [m19(16, pr), "tick 1000", play(0), "crc"] + [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", "crc")])
        crcs.append(([l.split()[1:3] for l in lines if l.startswith("crc ")], rcs(lines)[-1]))
    check("the rows' picture DRAWn and the rows themselves: the shadow (END) and the framebuffer CRCs equal at every step, the"
          " level eased 15 -> 4", (crcs[0][1], crcs[1][1], crcs[0][0] == crcs[1][0], len(crcs[0][0])), (0, 0, True, n))

    print("-- C4 F1: the read range (one interval, §5.6): each object a ROWS walk reads, put at the range's top — a write over"
          " its last byte closes the instance, the next word does not; a row the segment does not name is not in it")
    HIGH = 57344
    G65 = _glyph(5, 7, glyph_pixels(65))
    PREC = struct.pack("<HH", PW, PH) + rle1(PPIX)
    def layout(top):
        at = {"table": 20480, "record": 21504, "glyph": 22528, "font": 23552, "piece": 24576, "other": 25600}
        if top: at[top] = HIGH
        rec = _rrec(-1, 11, [("run", 15, at["font"] // 4, 0, 1, [(65, 6), (32, 6)]), ("piece", 15, at["piece"] // 4, 10, 1)])
        objs = {"table": _rt([at["record"] // 4, at["other"] // 4], 12), "record": rec, "glyph": G65,
                "font": _font({65: at["glyph"] // 4}), "piece": PREC, "other": rec}
        ends = {"table": 8 + 2 * 2, "record": 4 + 12 + 2 + 8, "glyph": 2 + len(rle1(glyph_pixels(65))), "font": 448,
                "piece": 4 + len(rle1(PPIX)), "other": 4 + 12 + 2 + 8}
        return [m19(at[k] // 4, v) for k, v in objs.items()], at, ends
    res = []
    for top in ("table", "record", "glyph", "font", "piece", "other"):
        ws, at, ends = layout(top)
        pr = ROWS(30, 0, 1, src=at["table"] // 4, area=(40, 40, 200, 60), xL=46, y=42)
        end = at[top] + ends[top]
        st = []
        ws_ = [m19((end - 1) // 4, b"\x00\x00\x00\x00"), m19((end + 3) // 4, b"\x00\x00\x00\x00")]
        if top == "other": ws_.insert(0, m19(at[top] // 4, b"\x00\x00\x00\x00"))   # its first word: its header
        for w in ws_:
            lines = run(lease + ["settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf] + ws +
                        [m19(16, pr), "tick 1000", play(0), "tick 1034", "wake", w, "inst 0"])
            st.append((rcs(lines)[-2], int(val(lines, "inst")[-1][1])))
        res.append(st)
    check("the table (8 + 2n B, its padding not), the named row's record (len B), its RUN's glyph record (2 + RLE), the font"
          " (448 B), its PIECE's record (4 + RLE), each at the top: the word holding its last byte closes it (EMPTY), the next"
          " word does not; the record of the row it does not name (m 1 of a table of 2) at the top: no word of it closes it",
          res, [[(0, 0), (0, 1)]] * 5 + [[(0, 1), (0, 1), (0, 1)]])

    print("-- C4 F1: the walk's refusals (5) one a case, the field rules (5), the values and the budget (12)")
    def ref(extra, pr=None, ents=None, flags_=ALL):
        st = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, flags_).hex(), "msg " + kf]
        e = REC4[:6] if ents is None else ents
        lines = run(st + writes + pw + recw + [m19(RT4, _rt(e, 12))] + list(extra) +
                    [m19(16, pr or ROWS(4, 0, 3, xL=46, y=42)), "tick 1000", play(0), "dmg"])
        r = rcs(lines)[-1]
        return dmg(lines)["refReason"] if r else 0
    BAD = REC4[12]
    def rec_at(r, ln=None, top=-1, h=11, extra=b""): return m19(BAD, _rrec(top, h, r, extra=extra, ln=ln))
    T = lambda *a, **k: m19(RT4, _rt(*a, **k))
    run0 = ("run", 15, F4, 0, 1, [(65, 6), (66, 6)])
    got = [ref([]),
           ref([T(REC4[:6], 12, n=0)]), ref([T(REC4[:6] + [REC4[0]] * 1019, 12, n=1025)]), ref([T(REC4[:6], 12, flags=2)]),
           ref([T(REC4[:6], 12, flags=0x80)]), ref([T(REC4[:6], 12, z=1)]),
           ref([m19(16382, struct.pack("<HhHBB", 6, 12, 0xFFFF, 0, 0))], pr=ROWS(4, 0, 3, src=16382, xL=46, y=42)),
           ref(["cachetail 4 " + _rrec(-1, 11, [("fill", 15, 0, 1, 4, 4)]).hex()], ents=[REC4[0], 16385] + REC4[2:6]),
           ref([], ents=[REC4[0], 0x3FFF] + REC4[2:6]),
           ref([rec_at([run0], ln=3)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([run0], ln=4 + 14 - 2)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([run0], extra=b"\x00\x00")], ents=[BAD] + REC4[1:6]),
           ref([rec_at([run0], extra=b"\x04\x0f")], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, F4, 0, 1, [])])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, F4, 0, 1, [(65, 6)], 1)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, F4, 0, 1, [(65, 6), (31, 6)])])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, F4, 0, 1, [(1, 6)])])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 0x2F, F4, 0, 1, [(65, 6)])])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 0x8F, F4, 0, 1, [(65, 6)])])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("piece", 0x4F, P4, 0, 1)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("fill", 0x1F, 0, 1, 4, 4)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("fill", 15, 0, 1, 0, 4)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("fill", 15, 0, 1, 4, 0)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("fill", 15, 0, 1, 4, 4, 1)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("piece", 15, 30208 // 4, 0, 1)]), m19(30208 // 4, struct.pack("<HH", 4, 2) + bytes([0x9F]))],
               ents=[BAD] + REC4[1:6]),
           ref([rec_at([("piece", 15, 0x3FFF, 0, 1)])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, F4, 0, 4, [(68, 6)])], top=-1, h=11)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, F4, 0, -2, [(65, 6)])], top=-1, h=11)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("piece", 15, P4, 0, 5)], top=-1, h=11)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("fill", 15, 0, 8, 4, 3)], top=-1, h=11)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, 0x3FF0, 0, 1, [(65, 6)])])], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, 30464 // 4, 0, 1, [(65, 6)])]), m19(30464 // 4, _font({65: 30976 // 4})),
                m19(30976 // 4, bytes([0, 3, 0x1F]))], ents=[BAD] + REC4[1:6]),
           # the cases below put something usable where a walk without the guard would read (a pin must)
           ref([rec_at([("fill", 15, 0, 1, 4, 4)], ln=4 + 8)], ents=[BAD] + REC4[1:6]),           # a FILL cut by len
           ref([rec_at([("piece", 15, P4, 0, 1)], ln=4 + 6)], ents=[BAD] + REC4[1:6]),            # a PIECE cut by len
           ref([rec_at([run0], ln=4 + 8)], ents=[BAD] + REC4[1:6]),                               # a RUN's head cut by len
           ref([rec_at([], extra=b"\x04" + _ritem(run0)[1:])], ents=[BAD] + REC4[1:6]),           # a type 4 shaped as a RUN
           ref([rec_at([], extra=b"\x00" + _ritem(run0)[1:])], ents=[BAD] + REC4[1:6]),           # a type 0 shaped as a RUN
           ref([m19(45056 // 4, _rt(REC4[:6] + [REC4[0]] * 1019, 12, n=1025))],
               pr=ROWS(4, 0, 3, src=45056 // 4, xL=46, y=42)),                                    # n 1025, the records intact
           ref([m19(16382, struct.pack("<HhHBB", 6, 12, 0xFFFF, 0, 0)), "cachetail 0 " + struct.pack("<6H", *REC4[:6]).hex()],
               pr=ROWS(4, 0, 3, src=16382, xL=46, y=42)),                                         # entries past the end, usable
           ref([m19(16383, struct.pack("<Hh", 6, 12)), "cachetail 0 " + (struct.pack("<HBB", 0xFFFF, 0, 0) + struct.pack("<6H", *REC4[:6])).hex()],
               pr=ROWS(4, 0, 3, src=16383, xL=46, y=42)),                                         # the header past the end
           ref([m19(16383, struct.pack("<HbB", 14, -1, 11)), "cachetail 0 " + _ritem(("fill", 15, 0, 1, 4, 4)).hex()],
               ents=[0x3FFF] + REC4[1:6])]                                                       # a record's len past the end
    check("ROWS taken; the walk's 5s: table n 0, n 1025, flags bit 1, flags bit 7, the reserved byte, the entries past the"
          " cache's end, a named entry outside the cache (the second word past its end, a usable record planted there; 0x3FFF), len 3, len cutting a RUN, two bytes left over"
          " (type 0), an item type 4, RUN n 0, its reserved byte, a code 31, a code 1, RUN opt bit 5, bit 7, PIECE opt bit"
          " 6, FILL opt bit 4, FILL w 0, h 0, its reserved byte, a PIECE record that does not decode (a token past w·h), one"
          " outside the cache, ink below the band (RUN, PIECE, FILL) and above it (RUN), a font outside the cache, a glyph"
          " record of w 0; a FILL, a PIECE and a RUN's head cut by len, an item type 4 and one of type 0 each shaped as a RUN,"
          " table n 1025 with its records intact, entries and a header running past the cache's end and a record's len past it"
          " (the bytes past the end planted usable)", got, [0] + [5] * 40)
    got = [ref([], ents=[REC4[0]] + REC4[1:3] + [0xFFFF, 0x3FFF, 7]),
           ref([rec_at([("run", 15, 0x3FFF, 0, 30, [(32, 6), (0, 6), (32, 4)])], top=-1, h=11)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([("run", 15, 0x3FFF, 0, 30, [(32, 6)]), ("fill", 3, 0, 0, 2, 2)], top=-1, h=11)], ents=[BAD] + REC4[1:6]),
           ref([rec_at([])], ents=[BAD] + REC4[1:6])]
    check("taken: bad entries on rows the segment does not name (CR F5); a RUN of only codes 32 and 0 whose font lies past the"
          " cache and whose y is outside the band (it names no glyph: CR F6), and with a FILL after it; a record of no items"
          " (len 4)", got, [0, 0, 0, 0])
    PR = lambda **kw: ROWS(4, 0, kw.pop("m", 3), **{**dict(xL=46, y=42), **kw})
    got = [ref([], pr=PR(m=0)), ref([], pr=PR(m=33)), ref([], pr=PR(m=3 | 0x40)), ref([], pr=PR(m=3 | 0x400)),
           ref([], pr=PR(m=3 | 0x8000)), ref([], pr=PR(role=3)), ref([], pr=PR(role=1)), ref([], pr=PR(role=2)),
           ref([], pr=PR(h1=1)), ref([], pr=PR(w0=1)), ref([], pr=PR(w1=1)), ref([], pr=PR(opt=0x40)), ref([], pr=PR(kind=3)),
           ref([], pr=PR(opt=0x80)), ref([], pr=PR(m=32)), ref([], pr=PR(m=1)), ref([], pr=PR(lvl1=16)),
           ref([], flags_=FLAG_DRAW2 | FLAG_ENGINE)]
    check("the field rules: m 0, m 33, aux1 bit 6, bit 10, bit 15, role 3: 5; role 1 and role 2 with N 0 taken (C4 F2: F1's"
          " stage limit lifted); h1 with role 0, w0, w1, opt bit 6, kind 3: 5; opt bit 7, m 32, m 1 taken; an eased level 16:"
          " 12; version 2 without EFFECTS: 5", got, [5] * 6 + [0, 0] + [5] * 5 + [0, 0, 0, 12, 5])
    cmds, ents = setup(6, 12)
    lines = run(cmds + [m19(16, ROWS(30, 0, 3, xL=46, y=42)), "tick 1000", play(0), "tick 1034", "wake", retarget(0, (1, 0, 0, 0)), "dmg"])
    check("a RETARGET of a ROWS instance is 12", (rcs(lines)[-1], dmg(lines)["refReason"]), (-1, 12))
    cmds, ents = setup(6, 12)
    lines = run(cmds + [m19(16, ROWS(6, 0, 3, back=3, flags=OWN, xL=46, y=42)), "tick 1000", play(0), "dmg"])
    check("ROWS in an OWN program played: taken (ROWS is never in place)", rcs(lines)[-1], 0)

    print("-- C4 F1: the budget — C at the cap (taken) and one past it (12); a plain row past an end adds nothing, RING m > n"
          " counts a row again")
    BW, BH = 640, 255
    BIGPIX = [1 + (y // 40) % 15 for y in range(BH) for x in range(BW)]
    BIG4 = 36864 // 4
    bigw = m19(BIG4, struct.pack("<HH", BW, BH) + rle1(BIGPIX))
    PCS = {BIG4: (BW, BH, BIGPIX)}
    RA, RB = REC4[13], REC4[14]
    recA = (0, 255, [("piece", 15, BIG4, 0, 0), ("fill", 9, 0, 0, 640, 255)])
    def recB(j, fh1, fw2): return (0, 255, [("fill", 7, 0, 0, 640, 255)] * j + [("fill", 7, 0, 0, 640, fh1), ("fill", 5, 0, 0, fw2, 1)])
    k = 4
    def C_of(rb, ring=0, aux0=0, m=k + 1):
        rc = {RA: recA, RB: rb}
        return 1024 + 640 * 480 + rows_term(k + 1, ring, [RA] * k + [RB], aux0, m, rc, PCS, 640, 480)
    j = 0
    while 8000000 - C_of(recB(j, 1, 1)) >= 254 * 640: j += 1
    D = 8000000 - C_of(recB(j, 1, 1))
    fh1, fw2 = 1 + D // 640, 1 + D % 640
    def capcase(rb, ring=0, aux0=0, m=k + 1):
        st = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
        pr = prog2(track([seg2(GLYPHS, 4, kind=2, src=RT4, lvl0=15, lvl1=15, aux0=aux0 & 0xFFFF, aux1=m, xL=0, y=0)], 3, (0, 0, 640, 480)))
        lines = run(st + [bigw, m19(RA, _rrec(*recA)), m19(RB, _rrec(*rb)), m19(RT4, _rt([RA] * k + [RB], 0, flags=ring)),
                          m19(16, pr), "tick 1000", play(0), "dmg", "cost 0"])
        r = rcs(lines)[-1]
        return (dmg(lines)["refReason"] if r else 0), C_of(rb, ring, aux0, m), (costs(lines)[0] if not r else None)
    at, over = recB(j, fh1, fw2), (recB(j, fh1, fw2 + 1) if fw2 < 640 else recB(j, fh1 + 1, 1))
    got = [capcase(at), capcase(over), capcase(at, m=k + 2), capcase(at, ring=1, m=k + 2), capcase(at, aux0=-1, m=k + 2)]
    check("the cap (8,000,000 u): rows naming a 640 x 255 PIECE and FILLs whose sizes bring C to the cap exactly — taken, its kept"
          " C the text's; a FILL one pixel wider (12); with the same table, a plain row past its end (taken, C unchanged); a RING"
          " table counting row 0 again (12); a plain table from -1 (taken, C unchanged)",
          [(g[0], g[1], g[2]) for g in got],
          [(0, 8000000, 8000000), (12, 8000001, None), (0, 8000000, 8000000), (12, got[3][1], None), (0, 8000000, 8000000)])
    print("  note  cap: %d coarse FILLs, the fine FILLs 640 x %d and %d x 1; RING's C %d" % (j, fh1, fw2, got[3][1]))

    print("-- C4 F1: a SET decides the field rules with every parameter 0 (an aux1 from a parameter: m 0, 5)")
    st = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
          "settings " + control(OP_FLAGS_SET, ALL | FLAG_BIND).hex(), "msg " + kf]
    got = []
    for kw in (dict(aux1=3), dict(aux1=0, pref0=pref(17, 0)), dict(aux1=3, pref0=pref(16, 0)), dict(aux1=0x103),
               dict(kind=3, aux1=0)):
        kw.setdefault("kind", 2)
        pr = prog2(track([seg2(GLYPHS, 4, src=RT4, lvl0=15, lvl1=15, xL=46, y=42, **kw)], 3, (40, 40, 200, 60)))
        lines = run(st + [m19(16, pr), M(bset(0, ANY, 4, 0, 1, 0)), "dmg"])
        got.append(dmg(lines)["refReason"] if rcs(lines)[-1] else 0)
    check("a SET of a ROWS program: m 3 taken; aux1 from pref 17 (m 0 at the SET) 5; aux0 from pref 16 taken; role 1 taken"
          " (C4 F2); a GLYPHS kind 3 (decided at the SET, nothing painted) 5", got, [0, 5, 0, 0, 5])


def c4_roles_checks(check, kf):
    import random
    print("-- C4 F2: Scramble's roles on ROWS (§8.4, §8.5) — the schedule κ = (i << 16) | j, the phases, the noise, PIECE and"
          " FILL per role, `box`; the alphabet's field rules, walk, read range and budget")
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    big = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_SIZE, 256).hex(),
           "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    writes, F4, AA, AB = glyphs_setup()
    ALA, ALB = [65, 66, 67, 68, 69, 70], [65, 32, 67, 70]
    def val(lines, w): return [l.split()[1:] for l in lines if l.startswith(w + " ")]
    def flat(g, area):
        l, t, w, h = area
        return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
    def costs(lines): return [int(l.split()[2]) for l in lines if l.startswith("cost ")]
    RT4, REC4 = 20480 // 4, [(21504 + 192 * q) // 4 for q in range(16)]
    P4, PW, PH = 28672 // 4, 9, 7
    PPIX = [((x * 5 + y * 3) % 16) if (x * y + x) % 3 else 0 for y in range(PH) for x in range(PW)]
    pieces = {P4: (PW, PH, PPIX)}
    GL = [65, 66, 67, 68, 69, 70]
    rnd = random.Random(0xC4F2)
    def rand_run(L, y=1):
        return ("run", L, F4, rnd.randint(-4, 6), y,
                [(rnd.choice(GL + GL + [32, 0]), rnd.choice((6, 7, 8, 5, -2, 0))) for _ in range(rnd.randint(4, 9))])
    recs = {}
    for q in range(6):
        items = [rand_run(rnd.choice((15, 12, 9)))]
        if q % 3 == 1: items.append(("fill", rnd.choice((4, 11)), rnd.randint(0, 30), 2, rnd.randint(3, 20), 5))
        if q % 3 == 2: items.insert(0, ("piece", 15, P4, rnd.randint(10, 40), 0))
        if q % 2 == 1: items.append(rand_run(13, 2))
        recs[REC4[q]] = (-1, 11, items)
    base_w = writes + [m19(P4, struct.pack("<HH", PW, PH) + rle1(PPIX))] + [m19(r, _rrec(*recs[r])) for r in REC4[:6]]
    def SEG(steps, aux0, m, role=0, N=0, opt=0, h0=0, **kw):
        sd = dict(kind=2, src=RT4, lvl0=15, lvl1=15, aux0=aux0 & 0xFFFF, aux1=m | (role << 8), h1=N, opt=opt, h0=h0)
        sd.update(kw)
        return seg2(GLYPHS, steps, **sd)
    def plays(cmds, pr, n, area, tag=0x1234):
        rd = "fpx %d %d %d %d" % area
        lines = run(cmds + [m19(16, pr), "tick 1000", play(0, tag=tag), rd] +
                    [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)] + ["cost 0", "dmg"])
        return lines, [x[0] for x in val(lines, "fpx")]
    def model(area, X, Y, ents, aux0, m, ring, pitch, layers, n, back=3, lvls=None):
        """layers: (role, N, seed, alphabet, box) drawn in order over the backdrop at steps 1..n"""
        out = []
        for k in range(1, n + 1):
            pic = {(area[0] + c, area[1] + r): back for r in range(area[3]) for c in range(area[2])}
            for role, N, seed, alpha, bx in layers:
                pic, _ = rows_model(pic, area, X, Y, 15 if lvls is None else lvls[k - 1], len(ents), pitch, ring, ents, aux0, m,
                                    recs, pieces, role=role, N=N, seed=seed, steps=n, step=k, alpha=alpha, box=bx)
            out.append(flat(pic, area))
        return out

    # the draw: each role, N >= 1 and N 0, the tag under opt bit 7, alphabet A and B (B holds 32: a noise 32 draws nothing)
    A, n = (40, 40, 200, 60), 10
    res, exp, notes = [], [], []
    def plain(cases):
      res, exp = [], []
      for role, N, opt, tag, alpha, a4 in cases:
        cmds = lease + base_w + [m19(RT4, _rt(REC4[:6], 12, a4=a4))]
        pr = prog2(track([SEG(n, 0, 5, role=role, N=N, opt=opt, h0=0x5A5A, xL=46, y=42)], 3, A))
        lines, pics = plays(cmds, pr, n, A, tag=tag)
        seed = 0x5A5A ^ (tag if opt & 0x80 else 0)
        want = model(A, 46, 42, REC4[:6], 0, 5, 0, 12, [(role, N, seed, alpha, False)], n)
        res.append((rcs(lines)[-1], pics == want)); exp.append((0, True))
        notes.append(len(set(want)))
      return res, exp
    # N >= 1 first, N 0 after it: a phase bound off by one reads the alphabet with N 0 (none named) and may end the harness,
    # so the comparison that shows it comes first
    check("the roles on a plain table, rows 0..4 at pitch 12 (RUNs with codes 0 and 32, advances -2 and 0, PIECEs, FILLs): role 1"
          " and role 2 with N 3 (alphabet A), N 2 and 4 with opt bit 7 and a tag (alphabet B, holding 32): every step 1..10"
          " equals the text's draw", *plain(((1, 3, 0, 0x1234, ALA, AA), (2, 3, 0, 0x1234, ALA, AA), (1, 2, 0x80, 0x4321, ALB, AB),
                                             (2, 4, 0x80, 0x4321, ALB, AB))))
    check("the roles with N 0 (the table names no alphabet), role 1 and role 2: every step equals the text's draw",
          *plain(((1, 0, 0, 0x1234, (), 0xFFFF), (2, 0, 0, 0x1234, (), 0xFFFF))))
    print("  note  roles: distinct pictures a play %s" % notes)
    no_tag = model(A, 46, 42, REC4[:6], 0, 5, 0, 12, [(1, 2, 0x5A5A, ALB, False)], n)
    tagged = model(A, 46, 42, REC4[:6], 0, 5, 0, 12, [(1, 2, 0x5A5A ^ 0x4321, ALB, False)], n)
    check("(the model) the tag changes the schedule: role 1 with opt bit 7 and without differ at some step", no_tag != tagged, True)

    # κ's row part and the RING wrap: one record at table rows 0 and 1, rows named from -1 (q 2, 0, 1, 2, 0)
    ents = [REC4[0], REC4[0], REC4[1]]
    res = []
    for role in (1, 2):
        cmds = lease + base_w + [m19(RT4, _rt(ents, 12, flags=1, a4=AA))]
        pr = prog2(track([SEG(n, -1, 5, role=role, N=3, h0=0x77, xL=46, y=42)], 3, A))
        lines, pics = plays(cmds, pr, n, A)
        res.append((rcs(lines)[-1], pics == model(A, 46, 42, ents, -1, 5, 1, 12, [(role, 3, 0x77, ALA, False)], n)))
    one = {REC4[0]: recs[REC4[0]]}
    def row_pics(q, band):
        ar = (40, 40, 200, 32)
        pics = [rows_model({(40 + c, 40 + r): 3 for r in range(32) for c in range(200)}, ar, 46, 42, 15, 3, 12, 0, [REC4[0]] * 3, q,
                           2, one, pieces, role=1, N=3, seed=0x77, steps=n, step=k, alpha=ALA)[0] for k in range(1, n + 1)]
        return [[pic[(40 + c, 41 + 12 * band + r)] for r in range(11) for c in range(200)] for pic in pics]
    check("a RING table naming one record at rows 0 and 1, rows from aux0 -1 (q 2, 0, 1, 2, 0: the key is the band's index,"
          " never q), roles 1 and 2: every step equals the text's; and (the model) the record at bands 0 and 1 shows two"
          " schedules, and at band 0 read from table row 0 and from row 1 one schedule",
          (res, row_pics(0, 0) != row_pics(0, 1), row_pics(0, 0) == row_pics(1, 0)), ([(0, True), (0, True)], True, True))

    # `box`: the leaving rows (role 1, box) drawn over the arriving ones (role 2) at the same place, a per-lens track's
    # right lens, the level eased 15 -> 5 (the box is 0 at every level), the last row cut by the area, with and without box
    AR, n = (50, 40, 200, 54), 9
    lv = [15 + _mul12(5 - 15, _E(1, n, k)) for k in range(1, n + 1)]
    res, pics2 = [], []
    for opt in (0x08, 0x00):
        cmds = lease + base_w + [m19(RT4, _rt(REC4[:6], 12, a4=AB))]
        tin = track([SEG(n, 1, 5, role=2, N=3, h0=0x31, xL=30, xR=44, y=42, lvl0=15, lvl1=5, ease=1)], 3, (40, 40, 200, 54), areaR=AR)
        tout = track([SEG(n, 0, 5, role=1, N=3, opt=opt, h0=0x31, xL=30, xR=44, y=42, lvl0=15, lvl1=5, ease=1)], 0xFF,
                     (40, 40, 200, 54), areaR=AR)
        lines, pics = plays(cmds, prog2(tin, tout), n, AR)
        # the two layers in order: the in rows over the backdrop, then the out rows (no backdrop) over them
        lay = []
        for k in range(1, n + 1):
            pic = {(AR[0] + c, AR[1] + r): 3 for r in range(AR[3]) for c in range(AR[2])}
            pic, _ = rows_model(pic, AR, 44, 42, lv[k - 1], 6, 12, 0, REC4[:6], 1, 5, recs, pieces, role=2, N=3, seed=0x31, steps=n,
                                step=k, alpha=ALB)
            pic, _ = rows_model(pic, AR, 44, 42, lv[k - 1], 6, 12, 0, REC4[:6], 0, 5, recs, pieces, role=1, N=3, seed=0x31, steps=n,
                                step=k, alpha=ALB, box=opt != 0)
            lay.append(flat(pic, AR))
        res.append((rcs(lines)[-1], pics == lay)); pics2.append(lay)
    check("`box`: role 1 with opt bit 3 drawn over role 2 at the same place (rows 0..4 over rows 1..5; kerned pairs, advances"
          " -2 and 0, codes 0 and 32, alphabet B's noise 32, PIECEs and FILLs, the last row cut by the area) on a per-lens track's"
          " right lens, the level eased 15 -> 5: every step equals the text's, with box and without; and the two plays differ",
          (res, pics2[0] != pics2[1]), ([(0, True), (0, True)], True))

    # the field rules (5), n - N (12), the alphabet's rules (5), the walk's band over the alphabet (5)
    def ref(pr, extra=(), a4=AA, ents=None, st=None, flags_=0):
        e = REC4[:6] if ents is None else ents
        lines = run((st or lease) + base_w + [m19(RT4, _rt(e, 12, a4=a4))] + list(extra) + [m19(16, pr), "tick 1000", play(0), "dmg"])
        r = rcs(lines)[-1]
        return dmg(lines)["refReason"] if r else 0
    PR = lambda steps=4, **kw: prog2(track([SEG(steps, 0, 3, **{**dict(xL=46, y=42), **kw})], 3, A))
    check("n - N below 1 by more than one (N 5 of 4 steps, N 255 of 254): 12 (a pin that fails by a comparison: with N = n"
          " the unguarded schedule divides by zero)", [ref(PR(role=1, N=5)), ref(PR(role=2, N=255, steps=254))], [12, 12])
    got = [ref(PR(role=1, N=1)), ref(PR(role=2, N=1)), ref(PR(role=1, N=0)), ref(PR(role=2, N=0)), ref(PR(role=1, N=3)),
           ref(PR(role=1, N=0x101)), ref(PR(role=2, N=0x8001)), ref(PR(role=1, N=0x100)), ref(PR(role=0, N=1)),
           ref(PR(role=0, N=0x100)), ref(PR(role=3, N=1)), ref(PR(role=3)),
           ref(PR(role=1, N=4)), ref(PR(role=2, N=5)), ref(PR(role=2, N=255, steps=255)), ref(PR(role=2, N=254, steps=255))]
    check("the field rules: roles 1 and 2 with N 1 and N 0, role 1 with N 3 of 4 steps taken; h1 bits 8-15 (0x101, 0x8001, 0x100"
          " with role 1 and 2), h1 with role 0 (N 1, and bit 8 alone), role 3 (N 1 and N 0): 5; n - N 0 and below (N 4 of 4,"
          " N 5 of 4, N 255 of 255): 12; N 254 of 255 taken", got, [0] * 5 + [5] * 7 + [12] * 3 + [0])
    CT, CL = 5888 // 4, 6000 // 4
    cel = [m19(CT, struct.pack("<HHH", 1, 0, CL) + bytes(2)), m19(CL, _cells([(A[0], A[1], 9, 10, F4, 65, 66, 1, 15)], AA, 1))]
    CEL = lambda opt: prog2(track([seg2(GLYPHS, 7, kind=0, src=CT, lvl0=15, lvl1=15, opt=opt)], 3, A))
    RRAIN = 6400 // 4
    rain = [m19(RRAIN, _rain(8, 3, 6, 9, F4, AB, 15, 4, 0, 1, 3, 2))]
    RAI = lambda opt: prog2(track([seg2(GLYPHS, 7, kind=1, src=RRAIN, lvl0=15, lvl1=15, opt=opt)], 3, A))
    got = [ref(PR(role=1, N=2, opt=0x08)), ref(PR(role=1, N=0, opt=0x88)), ref(PR(role=0, opt=0x08)), ref(PR(role=2, N=2, opt=0x08)),
           ref(PR(role=1, N=2, opt=0x04)), ref(PR(role=1, N=2, opt=0x48)),
           ref(CEL(0x00), cel), ref(CEL(0x08), cel), ref(RAI(0x00), rain), ref(RAI(0x08), rain)]
    check("`box` (opt bit 3): ROWS role 1 taken (with N 2, and N 0 with opt bit 7); with role 0 and role 2: 5; opt bit 2, and"
          " bit 6 beside bit 3: 5; CELLS and RAIN taken without it and 5 with it", got, [0, 0, 5, 5, 5, 5, 0, 5, 0, 5])
    G4 = {}
    at = 8192
    for code in GLYPHS_DEF:
        G4[code] = at // 4; at += (len(_glyph(*GLYPHS_DEF[code], glyph_pixels(code))) + 3) & ~3
    AX = 30720 // 4
    BAD = REC4[12]
    tall = (-1, 9, [("run", 15, F4, 0, 1, [(65, 6), (32, 5), (70, 6)])])            # 65 is 7 high: rows 1..7 of -1..7
    only32 = (-1, 11, [("run", 15, 0x3FFF, 0, 30, [(32, 6), (0, 4)])])            # names no glyph, its font past the cache
    ea = [BAD] + REC4[1:6]
    # compared first, on bytes the host can read (C4 F2's sweep: with the walk's whole alphabet test zeroed, the cases
    # after these paint an alphabet the cache does not hold and end the harness before their comparison)
    got = [ref(PR(role=1, N=1), [m19(0xFFFF, bytes([3, 65, 66, 67]))], a4=0xFFFF, st=big),
           ref(PR(role=1, N=1), [m19(16383, bytes([5, 65, 66, 67])), "cachetail 0 " + bytes([68, 69, 0, 0]).hex()], a4=16383)]
    check("the alphabet's own rule, on readable bytes: off4 0xFFFF with a well-formed alphabet planted there (a 256-KiB"
          " cache), and an alphabet whose bytes run past the cache's end (planted usable): 5", got, [5, 5])
    got = [ref(PR(role=1, N=1), a4=0xFFFF), ref(PR(role=2, N=1), a4=0xFFFF),
           ref(PR(role=1, N=1), [m19(AX, _alpha([]))], a4=AX), ref(PR(role=1, N=1), [m19(AX, _alpha([65, 31]))], a4=AX),
           ref(PR(role=1, N=1), [m19(AX, _alpha([65, 0]))], a4=AX),
           ref(PR(role=1, N=0), a4=16383), ref(PR(role=0), [m19(AX, _alpha([65, 31]))], a4=AX), ref(PR(role=1, N=0), [m19(AX, _alpha([]))], a4=AX),
           ref(PR(role=1, N=1), [m19(AX, _alpha([65, 71]))], a4=AX), ref(PR(role=0), [m19(AX, _alpha([65, 71]))], a4=AX),
           ref(PR(role=1, N=1), [m19(BAD, _rrec(*tall)), m19(AX, _alpha([65, 66, 68]))], a4=AX, ents=ea),
           ref(PR(role=1, N=1), [m19(BAD, _rrec(*tall)), m19(AX, _alpha([65, 66, 67]))], a4=AX, ents=ea),
           ref(PR(role=0), [m19(BAD, _rrec(*tall)), m19(AX, _alpha([65, 66, 68]))], a4=AX, ents=ea),
           ref(PR(role=2, N=0), [m19(BAD, _rrec(*tall)), m19(AX, _alpha([65, 66, 68]))], a4=AX, ents=ea),
           ref(PR(role=1, N=1), [m19(BAD, _rrec(*only32)), m19(AX, _alpha([65, 66]))], a4=AX, ents=ea)]
    check("the alphabet (roles 1 and 2 with N >= 1): 0xFFFF 5 (role 1, role 2); n 0, a code 31, a code 0: 5; not"
          " read with N 0 (off4 16383) nor with role 0 (a code 31 there), nor with N 0 (n 0 there): taken; an alphabet code"
          " (71) whose glyph the RUN's font does not hold: 5 with N 1, taken with role 0; an alphabet glyph (68, 8 high) below"
          " the band the RUN's own glyphs fit: 5 (a shorter alphabet taken; role 0 and role 2 with N 0 taken); a RUN of only"
          " codes 32 and 0 (font past the cache, y outside the band) walks no alphabet: taken",
          got, [5, 5, 5, 5, 5, 0, 0, 0, 5, 0, 5, 0, 0, 0, 0])
    st_ = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, ALL | FLAG_BIND).hex(), "msg " + kf]
    got = []
    for kw in (dict(role=1, N=2), dict(role=2, N=2, opt=8), dict(role=1, N=0x102), dict(role=3), dict(role=1, N=2, opt=8)):
        lines = run(st_ + [m19(16, PR(**kw)), M(bset(0, ANY, 4, 0, 1, 0)), "dmg"])
        got.append(dmg(lines)["refReason"] if rcs(lines)[-1] else 0)
    check("a SET (no record walked) decides the role's field rules: role 1 N 2 taken, role 2 with box 5, h1 bit 9 5, role 3 5,"
          " role 1 with box taken", got, [0, 5, 5, 5, 0])

    # the read range: the alphabet's n + 1 bytes and a glyph record only the alphabet names, each at the range's top
    HIGH = 57344
    F4C = 31744 // 4
    def rng(top, role, N):
        a_at = HIGH if top == "alpha" else 32768
        g_at = HIGH if top == "glyph" else 33792
        fontc = _font({**{c: G4[c] for c in GLYPHS_DEF}, 32: 0xFFFF, 69: g_at // 4})
        alpha = _alpha([65, 69, 32])
        rec = (-1, 11, [("run", 15, F4C, 0, 1, [(65, 6), (66, 6)])])
        ends = {"alpha": a_at + 4, "glyph": g_at + 2 + len(rle1(glyph_pixels(69)))}
        res = []
        for w in (m19((ends[top] - 1) // 4, bytes(4)), m19((ends[top] + 3) // 4, bytes(4))):
            lines = run(lease + base_w + [m19(F4C, fontc), m19(g_at // 4, _glyph(7, 7, glyph_pixels(69))), m19(a_at // 4, alpha),
                                          m19(REC4[0], _rrec(*rec)), m19(RT4, _rt([REC4[0]], 12, a4=a_at // 4)),
                                          m19(16, prog2(track([SEG(30, 0, 1, role=role, N=N, xL=46, y=42)], 3, A))),
                                          "tick 1000", play(0), "tick 1034", "wake", w, "inst 0"])
            res.append((rcs(lines)[-2], int(val(lines, "inst")[-1][1])))
        return res
    got = [rng("alpha", 1, 2), rng("glyph", 2, 2), rng("alpha", 0, 0), rng("glyph", 1, 0)]
    check("the read range with role 1 or 2 and N >= 1: the alphabet (n + 1 B) and a glyph record only the alphabet names, each at"
          " the range's top — the word holding its last byte closes the instance (EMPTY), the next word does not; with role 0,"
          " and with N 0, neither is in it", got, [[(0, 0), (0, 1)], [(0, 0), (0, 1)], [(0, 1), (0, 1)], [(0, 1), (0, 1)]])

    # the budget: the kept C against §8.5's term (the alphabet's Lg and g, `box`'s area + 372), then two cap pairs
    brecs = {REC4[0]: (-1, 11, [("run", 15, F4, 0, 1, [(70, 6), (66, -2), (32, 5), (70, 0), (65, 9)])]),
             REC4[1]: (0, 10, [("run", 12, F4, 3, 1, [(66, 7), (0, 3), (70, 300 - 256)]), ("fill", 3, 0, 0, 4, 4)])}
    def cterm(role, N, box, alpha):
        return 1024 + 200 * 60 + rows_term(2, 0, REC4[:2], 0, 2, brecs, pieces, 200, 60, alpha=alpha if role and N else (), box=box)
    got, want = [], []
    for role, N, opt, a4, alpha in ((0, 0, 0, AA, ALA), (1, 0, 0, AA, ALA), (1, 2, 0, AX, [69, 32]), (2, 2, 0, AX, [69, 32]),
                                    (1, 2, 8, AX, [69, 32]), (1, 0, 8, AX, [69, 32]), (1, 1, 8, AA, ALA)):
        lines = run(lease + base_w + [m19(r, _rrec(*brecs[r])) for r in REC4[:2]] + [m19(AX, _alpha([69, 32])),
                    m19(RT4, _rt(REC4[:2], 12, a4=a4)), m19(16, prog2(track([SEG(4, 0, 2, role=role, N=N, opt=opt, xL=46, y=42)], 3, A))),
                    "tick 1000", play(0), "cost 0"])
        got.append((rcs(lines)[-1], costs(lines))); want.append((0, [cterm(role, N, opt != 0, alpha)]))
    check("the kept C: role 0; role 1 N 0; roles 1 and 2 with N 2 and an alphabet of 69 (7 x 7, wider and longer than the codes')"
          " and 32; role 1 with box and N 2, with N 0, and with alphabet A: each the text's (box: min(max(adv, 0), Wa)·min(h, Ha) +"
          " 372 a code other than 0 and 32, advances -2 and 0 adding 372 alone)", got, want)
    print("  note  budget: C %s" % [w[1][0] for w in want])
    BW, BH = 640, 255
    BIGPIX = [1 + (y // 40) % 15 for y in range(BH) for x in range(BW)]
    BIG4 = 36864 // 4
    bigw = m19(BIG4, struct.pack("<HH", BW, BH) + rle1(BIGPIX))
    PCS = {BIG4: (BW, BH, BIGPIX)}
    RA, RB, RC = REC4[13], REC4[14], REC4[15]
    recA = (0, 255, [("piece", 15, BIG4, 0, 0), ("fill", 9, 0, 0, 640, 255)])
    def recB(j, fh1, fw2): return (0, 255, [("fill", 7, 0, 0, 640, 255)] * j + [("fill", 7, 0, 0, 640, fh1), ("fill", 5, 0, 0, fw2, 1)])
    def capcase(rc, alpha, box, N=1, solve=True, bump=0):
        k = 3
        ents = [RA] * k + [RB, RC]
        def C_of(rb):
            return 1024 + 640 * 480 + rows_term(k + 2, 0, ents, 0, k + 2, {RA: recA, RB: rb, RC: rc}, PCS, 640, 480, alpha=alpha, box=box)
        j = 0
        while 8000000 - C_of(recB(j, 1, 1)) >= 254 * 640: j += 1
        D = 8000000 - C_of(recB(j, 1, 1))
        fh1, fw2 = 1 + D // 640, 1 + D % 640 + bump
        rb = recB(j, fh1, fw2)
        pr = prog2(track([seg2(GLYPHS, 4, kind=2, src=RT4, lvl0=15, lvl1=15, aux1=(k + 2) | 0x100, h1=N, opt=8 if box else 0,
                               xL=0, y=0)], 3, (0, 0, 640, 480)))
        lines = run(lease + writes + [bigw, m19(AX, _alpha(alpha or [65])), m19(RA, _rrec(*recA)), m19(RB, _rrec(*rb)),
                                      m19(RC, _rrec(*rc)), m19(RT4, _rt(ents, 0, a4=AX)), m19(16, pr), "tick 1000", play(0), "dmg", "cost 0"])
        r = rcs(lines)[-1]
        return (dmg(lines)["refReason"] if r else 0), C_of(rb), (costs(lines)[0] if not r else None)
    rcbox = (0, 255, [("run", 15, F4, 0, 0, [(65, 0), (66, -3)])])                 # two boxes of no area: 372 each
    rcal = (0, 255, [("run", 15, F4, 0, 0, [(70, 5)])])                           # 70 (5 x 5) against 69 (7 x 7)
    got = [capcase(rcbox, (), True, N=0), capcase(rcbox, (), True, N=0, bump=1), capcase(rcal, [69], False),
           capcase(rcal, [69], False, bump=1)]
    check("the cap (8,000,000 u) decided by `box`'s term (two codes of advance 0 and -3: 372 each) and by the alphabet's (69's"
          " Lg and g over the RUN's 70): at the cap taken with the text's C, one FILL pixel more 12",
          [(g[0], g[1], g[2]) for g in got], [(0, 8000000, 8000000), (12, 8000001, None), (0, 8000000, 8000000), (12, 8000001, None)])


def c4_place_checks(check, kf):
    """C4 F2X (§8.5 as C0R wrote it): one schedule a place. Two rows of different lengths and pens over one area — the
    arriving track (role 2, backdrop 3) drawn first, the leaving track (role 1, backdrop none) over it — on a RING table,
    the arriving segment's first row wrapping (aux0 -2: table rows 2, 3), so every band's table row differs from its index.
    The pens keep each glyph's ink apart: the leaving rows' glyphs at 16·s, the arriving rows' at 16·s + 8, each at most 7
    wide, so the column 16·s + 7 is inked by no glyph and shows a leaving glyph's box alone. A glyph is "drawn" at a step
    when its 7 columns by the band hold a pixel other than 0 and 3 (alphabet A: no noise 32). Each play is also compared
    with the model (rows_model) pixel for pixel."""
    print("-- C4 F2X: one schedule a place (§8.5): κ = (i << 16) | j, the split at h = s + ⌈N/2⌉, a glyph with no partner,"
          " a role with no partner segment, `box` for t < h")
    ALL = FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS
    lease = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, ALL).hex(), "msg " + kf]
    writes, F4, AA, AB = glyphs_setup()
    ALA = [65, 66, 67, 68, 69, 70]
    RT4, R4 = 20480 // 4, [(21504 + 192 * q) // 4 for q in range(4)]
    A, X, Y, PITCH = (40, 40, 240, 40), 40, 42, 12
    # (slot, code) a row: the leaving rows (bands 0, 1) at table rows 0, 1, the arriving ones at 2, 3. Band 0: the leaving row
    # longer, a 32 against a glyph; band 1: the arriving row longer, a 0 and a 32 against glyphs. Pens differ at most places.
    ROWS = {0: [(0, 65), (1, 66), (2, 32), (4, 68), (5, 69), (7, 70), (8, 65)],
            1: [(0, 67), (1, 0), (2, 69), (3, 66)],
            2: [(0, 70), (2, 65), (3, 66), (4, 67)],
            3: [(0, 68), (1, 65), (3, 70), (4, 32), (6, 67), (7, 69)]}
    def items(q):
        sl, off = ROWS[q], (0 if q < 2 else 8)
        gl = [(c, 16 * ((sl[k + 1][0] if k + 1 < len(sl) else sl[k][0] + 1) - sl[k][0])) for k, (_, c) in enumerate(sl)]
        return [("run", 15, F4, 16 * sl[0][0] + off, 1, gl)]
    recs = {R4[q]: (-1, 11, items(q)) for q in range(4)}
    cmds = lease + writes + [m19(r, _rrec(*recs[r])) for r in R4] + [m19(RT4, _rt(R4, PITCH, flags=1, a4=AA))]
    def SEG(n, aux0, role, N, opt=0, h0=0x2C4F):
        return seg2(GLYPHS, n, kind=2, src=RT4, lvl0=15, lvl1=15, aux0=aux0 & 0xFFFF, aux1=2 | (role << 8), h1=N, opt=opt, h0=h0,
                    xL=X, y=Y)
    def plays(pr, n, tag):
        rd = "fpx %d %d %d %d" % A
        lines = run(cmds + [m19(16, pr), "tick 1000", play(0, tag=tag), rd] +
                    [x for j in range(1, n) for x in (f"tick {1000 + 34 * j}", "wake", rd)] + ["dmg"])
        pics = [[int(ch, 16) for ch in l.split()[1]] for l in lines if l.startswith("fpx ")]
        return rcs(lines)[-1], pics
    def px(pic, x, y): return pic[(y - A[1]) * A[2] + (x - A[0])]
    def drawn(pic, band, x0):
        return any(px(pic, X + x0 + c, Y + PITCH * band + r) not in (0, 3) for r in range(-1, 10) for c in range(7))
    def boxed(pic, band, slot): return px(pic, X + 16 * slot + 7, Y + PITCH * band + 3) == 0
    def places(band, q_out, q_in):
        o, a = ROWS[q_out] if q_out is not None else [], ROWS[q_in] if q_in is not None else []
        return [(j, o[j] if j < len(o) else None, a[j] if j < len(a) else None) for j in range(max(len(o), len(a)))]
    def glyph(e): return e is not None and e[1] not in (0, 32)
    def model(n, N, seed, layers):
        out = []
        for t in range(1, n + 1):
            pic = {(A[0] + c, A[1] + r): 3 for r in range(A[3]) for c in range(A[2])}
            for role, aux0, bx in layers:
                pic, _ = rows_model(pic, A, X, Y, 15, 4, PITCH, 1, R4, aux0, 2, recs, {}, role=role, N=N, seed=seed, steps=n,
                                    step=t, alpha=ALA, box=bx)
            out.append([pic[(A[0] + c, A[1] + r)] for r in range(A[3]) for c in range(A[2])])
        return out
    def h_of(seed, n, N, band, j): return 1 + H2(seed, (band << 16) | j) % (n - N) + (N + 1) // 2
    # each case: (n, N, opt, tag). N 3 (odd: the split), N 4 (even), N 1 (role 1 alone draws the noise), opt bit 7 with a tag
    CASES = [(12, 3, 0, 0x1234), (12, 4, 0, 0x1234), (12, 1, 0, 0x1234), (11, 5, 0x80, 0x6D2B)]
    pair_bad, lone_bad, alone_bad, box_bad, mres, pairs, lones = [], [], [], [], [], 0, 0
    for n, N, opt, tag in CASES:
        seed = 0x2C4F ^ (tag if opt & 0x80 else 0)
        for bx in (False, True):
            pr = prog2(track([SEG(n, -2, 2, N, opt)], 3, A), track([SEG(n, 0, 1, N, opt | (8 if bx else 0))], 0xFF, A))
            rc, pics = plays(pr, n, tag)
            mres.append((rc, pics == model(n, N, seed, [(2, -2, False), (1, 0, bx)])))
            for t in range(1, n + 1):
                pic = pics[t - 1] if len(pics) == n else [3] * (A[2] * A[3])
                for band in (0, 1):
                    for j, o, a in places(band, band, band + 2):
                        h = h_of(seed, n, N, band, j)
                        go = drawn(pic, band, 16 * o[0]) if glyph(o) else False
                        if glyph(o) and bx and boxed(pic, band, o[0]) != (t < h): box_bad.append((n, N, t, band, j))
                        if bx: continue
                        ga = drawn(pic, band, 16 * a[0] + 8) if glyph(a) else False
                        if glyph(o) and glyph(a):
                            pairs += 1
                            if go + ga != 1 or go != (t < h): pair_bad.append((n, N, t, band, j, go, ga))
                        elif glyph(o) or glyph(a):
                            lones += 1
                            if go != (glyph(o) and t < h) or ga != (glyph(a) and t >= h): lone_bad.append((n, N, t, band, j, go, ga))
        # each role alone over the area (its own track, backdrop 3): every glyph runs its own half
        for role, aux0, bx in ((1, 0, False), (1, 0, True), (2, -2, False)):
            pr = prog2(track([SEG(n, aux0, role, N, opt | (8 if bx else 0))], 3, A))
            rc, pics = plays(pr, n, tag)
            mres.append((rc, pics == model(n, N, seed, [(role, aux0, bx)])))
            for t in range(1, n + 1):
                pic = pics[t - 1] if len(pics) == n else [3] * (A[2] * A[3])
                for band in (0, 1):
                    for j, e in enumerate(ROWS[band if role == 1 else band + 2]):
                        if not glyph(e): continue
                        h = h_of(seed, n, N, band, j)
                        g = drawn(pic, band, 16 * e[0] + (0 if role == 1 else 8))
                        if g != ((t < h) if role == 1 else (t >= h)): alone_bad.append((role, n, N, t, band, j, g))
                        if bx and boxed(pic, band, e[0]) != (t < h): box_bad.append(("alone", n, N, t, band, j))
    check("one schedule a place: two rows of different lengths and pens over one area (the arriving track first, the leaving"
          " track over it; RING, first rows 0 and -2), N 3, 4, 1 and 5 with opt bit 7 and a tag: at every step and place where"
          " both have a glyph exactly one is drawn, the leaving one for t < h = s + ⌈N/2⌉ with κ = (band << 16) | j"
          " (%d step-places)" % pairs, pair_bad[:6], [])
    check("a glyph with no partner (the other row shorter, or a 0 or 32 at its place): the leaving one drawn for t < h alone,"
          " the arriving one from h alone (%d step-places)" % lones, lone_bad[:6], [])
    check("a role with no partner segment (role 1 alone, with and without box; role 2 alone; each over a level-3 backdrop): each"
          " glyph runs its own half — role 1 drawn for t < h, role 2 from h", alone_bad[:6], [])
    check("`box` with the place's phases: the leaving glyph's box (its pen's column 7, inked by no glyph) is filled for t < h"
          " and not from h — over the arriving track and alone", box_bad[:6], [])
    check("every play of this group (%d) taken and equal to the text's draw (rows_model) at every step" % len(mres), mres,
          [(0, True)] * len(mres))

def skip_list_checks(check, kf):
    """AFX-2 (Damage decisions D65 item 1): run_vectors.py and run_self_test.py read one list of the vectors not run by
    design (self_test_skips.json). In a temporary directory: the committed v1-keyframe (no "features" key, so it runs on
    every build) beside a vector written for features no build reports (1), named once as a vector the list names and
    once as one it does not. Named: both tools leave it not run by design, count it in their closing line and exit 0.
    Not named: both list it as not run and exit 1. No committed vector is touched."""
    import contextlib, io, tempfile
    import run_self_test
    print("-- AFX-2: the list of vectors not run by design, in both tools (D65 item 1)")
    kfv = json.loads((run_vectors.DEFAULT_DIR / "v1-keyframe.json").read_text())
    listed = sorted(k for k in json.loads((HERE / "self_test_skips.json").read_text()) if not k.startswith("_"))[0]
    def tools(name):
        """(run_vectors' status, its closing line, run_self_test's status, its closing line) over the keyframe and a
        vector called `name` written for features [1]."""
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "v1-keyframe.json").write_text(json.dumps(kfv))
            (pathlib.Path(td) / f"{name}.json").write_text(json.dumps(dict(kfv, name=name, features=[1])))
            saved = run_vectors.build, run_vectors.DEFAULT_DIR
            run_vectors.build = lambda: None             # built once, at this file's start
            run_vectors.DEFAULT_DIR = pathlib.Path(td)   # run_self_test.py reads its vectors from here
            try:
                got = []
                for m in (lambda: run_vectors.main(["--dir", td]), lambda: run_self_test.main([])):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        try: rc = m()
                        except SystemExit as e: rc = "harness error: " + str(e)
                    got += [rc, [l for l in out.getvalue().splitlines() if l.startswith("RESULT")][-1:]]
            finally:
                run_vectors.build, run_vectors.DEFAULT_DIR = saved
        return got
    rv, rvl, st, stl = tools(listed)
    check(f"skip list: a vector the list names ({listed}), not run for its features — run_vectors.py runs the rest, counts"
          " it not run by design and exits 0",
          (rv, rvl, ), (0, ["RESULT: every vector matches — ran 1; not run by design 1 (self_test_skips.json); not run "
                             "otherwise 0 (features not this build's, %#x)" % FEATURES]))
    check("skip list: the same vector — run_self_test.py counts it skipped by the list and exits 0",
          (st, stl), (0, ["RESULT: the self-test path agrees with the normal path — ran 1; skipped by self_test_skips.json 1;"
                          " skipped otherwise 0 (features not this build's, %#x); no self-test form 0" % FEATURES]))
    rv, rvl, st, stl = tools("afx2-not-listed")
    check("skip list: a vector the list does not name, not run for its features — run_vectors.py lists it NOT RUN and exits 1",
          (rv, rvl), (1, ["RESULT: 0 mismatch(es), 1 not run — ran 1; not run by design 0 (self_test_skips.json); not run "
                          "otherwise 1 (features not this build's, %#x)" % FEATURES]))
    check("skip list: the same vector — run_self_test.py fails it and exits 1",
          (st, stl), (1, ["RESULT: 1 mismatch(es) — ran 1; skipped by self_test_skips.json 0; skipped otherwise 1 (features"
                          " not this build's, %#x); no self-test form 0" % FEATURES]))

def same_key_checks(check, kf):
    """C4 FXa (Damage FIRMWARE.md §8.10): run_vectors.py's "same" key on a small vector of this file's own, in a temporary
    directory, filled by the runner (no committed vector is touched). Steps: keyframe A; a tick; keyframe B; A again; the
    stock compositor's repaint with no lease (the shadow stays A, the panel becomes the stock fill). Equal pairs pass and
    are written; a pair whose shadows differ, and one whose panels alone differ, fail the run, and with --write the file
    is not written; a malformed key ends the run before it runs."""
    import contextlib, io, tempfile
    print("-- C4 FXa: run_vectors.py's \"same\" key (§8.10)")
    k2 = json.loads((run_vectors.DEFAULT_DIR / "v1-keyframe.json").read_text())["steps"][1]["ops"][0]["msg"]
    steps = [{"ops": [{"tick": 1000}, {"msg": kf}]}, {"ops": [{"tick": 1100}]}, {"ops": [{"msg": k2}]},
             {"ops": [{"msg": kf}]}, {"ops": [{"stock": True}]}]
    def runner(td, *args):
        out, saved = io.StringIO(), run_vectors.build
        run_vectors.build = lambda: None                 # built once, at this file's start
        try:
            with contextlib.redirect_stdout(out):
                try: rc = run_vectors.main([*args, "--dir", td, "fxa-same"])
                except SystemExit as e: rc = "harness error: " + str(e)
        finally:
            run_vectors.build = saved
        return rc, out.getvalue()
    def go(write_same, check_same=None):
        """--write with `write_same`, then (when given) the check with "same" changed to `check_same` — an input key, not
        an expectation: (the write's (status, text, steps filled), the check's (status, text))."""
        with tempfile.TemporaryDirectory() as td:
            f = pathlib.Path(td) / "fxa-same.json"
            f.write_text(json.dumps({"name": "fxa-same", "panel": True, "same": write_same, "steps": steps}))
            rc, text = runner(td, "--write")
            filled = sum("expect" in st for st in json.loads(f.read_text())["steps"])
            if check_same is None: return (rc, text, filled), None
            vec = json.loads(f.read_text()); vec["same"] = check_same; f.write_text(json.dumps(vec))
            return (rc, text, filled), runner(td)
    w, c = go([[0, 1], [0, 3]], [[0, 1], [0, 3]])
    check("same: pairs whose answers are equal (a tick; the keyframe drawn again) — written, then checked: both pass",
          (w[0], w[2], c[0], '2 "same" pair(s) equal' in c[1]), (0, 5, 0, True))
    w, c = go([[0, 1]], [[0, 2]])
    check("same: a pair whose shadows differ (keyframe A, keyframe B) fails the run, on both lenses",
          (c[0], "same [0, 2]: the shadow of lens L differs" in c[1], "same [0, 2]: the shadow of lens R differs" in c[1]),
          (1, True, True))
    w, c = go([[0, 1]], [[0, 4]])
    check("same: a pair whose panels alone differ (the stock repaint) fails the run: the panel is compared",
          (c[0], "same [0, 4]: the panel differs" in c[1], "shadow" in c[1]), (1, True, False))
    w, _ = go([[0, 2]])
    check("same: with --write, a pair that differs fails the run and the file is not written",
          (w[0], "NOT WRITTEN" in w[1], w[2]), (1, True, 0))
    for bad in ([[1, 0]], [[0, 5]], [[0]], [[0, True]], {"0": 1}):
        w, _ = go(bad)
        check(f"same: the malformed key {bad!r} ends the run as a harness error, nothing written",
              (str(w[0]).startswith('harness error: fxa-same: a "same" key is'), w[2]), (True, 0))

# ---- ANIM AF1 (Damage FIRMWARE.md §12.2-§12.5, §12.8-§12.10): the vacated part's `new` (0x10 at rest, 0x11 attached) and
# its ramp, the line profile, FLOW (verb 7), the later track that waits out the move, SHRINK's carry, row profile and
# quiver, and the column map — written from the contract text, never from the C ----
FLOW = 7
VNEW, VATT = 0x10, 0x11
PROF4, TAB4 = 1024, 1536                    # off4 of the profiles (byte 4096) and of the tables (byte 6144)
def prof(*P, z=0): return bytes([len(P), z]) + struct.pack(f"<{len(P)}H", *P)       # n u8 · 0 u8 · P[n] u16 (§12.3)
def prof_P(P, lam, NL):
    """§12.3: P(λ) over NL lines — P[0] when n = 1 or NL = 1; else linear between entries (u32), the last on line NL - 1"""
    n = len(P)
    if n == 1 or NL == 1: return P[0]
    i, nu = divmod(lam * (n - 1), NL - 1)
    return P[n - 1] if i == n - 1 else (P[i] * (NL - 1 - nu) + P[i + 1] * nu) // (NL - 1)
def lutl(level): return [(i * level) // 15 for i in range(16)]           # §2's v1 LUT (make_lut), no inverse
def vac_pix(src, j, s):
    """§12.2: a vacated pixel whose source value is s (0 outside the area) at the segment's local step j"""
    v, r = src & 0xFF, src >> 8
    if v <= 15: return v
    return s if r == 0 or j >= r else lutl((15 * j) // r)[s]
def flow_F(f0, f1, e): return _s32(f0 + _mul12(f1 - f0, e))             # §12.4: F = f0 + (((f1 - f0)·e + 2048) >> 12)

def flow_old_model(base, shadow, area, mv, b, k, f0, f1, P, src):
    """§12.4 kind 0 (axis V) from base step b to k: line λ = (x - l) >> 1 moved down by Ō = min(O, Ha)"""
    l, t, Wa, Ha = area
    NL = (Wa + 1) >> 1
    def Ob(kk, lam): return min(_mul(prof_P(P, lam, NL), flow_F(f0, f1, mv.e(kk))) >> 12, Ha)
    G, j, out = mv.G(b, k), mv.j(k), {}
    for x in range(l, l + Wa):
        ok, ob = Ob(k, (x - l) >> 1), Ob(b, (x - l) >> 1)
        for Y in range(t, t + Ha):
            if Y >= t + ok: out[(x, Y)] = G[base[(x, Y - (ok - ob))]]; continue
            sy = Y if src & 0xFF == VNEW else Y + Ha - ok
            out[(x, Y)] = vac_pix(src, j, shadow[(x, sy)] if src & 0xFF >= VNEW else 0)
    return out

def flow_new_model(shadow, before, area, axis, F, P, lvl):
    """§12.4 kind 4: over the backdrop (`before`), the shadow's lines displaced by O through make_lut(lvl); a pixel whose
    source lies outside the area is not drawn"""
    l, t, Wa, Ha = area
    NL = (Wa + 1) >> 1 if axis == 0 else Ha
    lut, out = lutl(lvl), dict(before)
    for x in range(l, l + Wa):
        for Y in range(t, t + Ha):
            O = _mul(prof_P(P, (x - l) >> 1 if axis == 0 else Y - t, NL), F) >> 12
            sx, sy = (x, Y - O) if axis == 0 else (x - O, Y)
            if l <= sx < l + Wa and t <= sy < t + Ha: out[(x, Y)] = lut[shadow[(sx, sy)]]
    return out

def shrink2_model(base, shadow, area, mv, b, k, w0, w1, h0, h1, anchor, src, carry=False, P=None, dxL=0):
    """§7.5 with §12.5's carry, row profile and quiver and §12.2's vacate, from base step b to k"""
    l, t, Wa, Ha = area
    def size(kk, full, s0, s1):
        if (s0 | s1) == 0: return full
        return full if kk == 0 and not carry else s0 + _mul12(s1 - s0, mv.e(kk))
    Wb, Wk, Hb, Hk = size(b, Wa, w0, w1), size(k, Wa, w0, w1), size(b, Ha, h0, h1), size(k, Ha, h0, h1)
    def Wr(W, r): return W if P is None else min(Wa, W + ((W * prof_P(P, r, Ha) + 2048) >> 12))
    def places(full, sz, a):
        o = (full - sz) >> 1 if a == 1 else full - sz if a == 2 else 0
        return {R: o + r for r, R in enumerate(sorted(drop_order(full)[:sz]))}
    j, J = mv.j(k), 0
    if mv.pre < k <= mv.pre + mv.n:                                          # the quiver: inside the segment's own steps
        c, i = 0, j
        while i >= 1 and _E(mv.ease, mv.n, i, mv.tab) == _E(mv.ease, mv.n, i - 1, mv.tab): c += 1; i -= 1
        J = dxL if c % 2 else 0
    inv_r, rowsb = {v: R for R, v in places(Ha, Hk, anchor & 3).items()}, places(Ha, Hb, anchor & 3)
    G, out = mv.G(b, k), {}
    for qy in range(Ha):
        Wkr, Wbr = Wr(Wk, qy), Wr(Wb, qy)
        inv_c, colsb = {v: C for C, v in places(Wa, Wkr, anchor >> 2).items()}, places(Wa, Wbr, anchor >> 2)
        for qx in range(Wa):
            X, Y = l + qx, t + qy
            if qy in inv_r and qx in inv_c:
                out[(X, Y)] = G[base[(l + colsb[inv_c[qx]], t + rowsb[inv_r[qy]])]]; continue
            sx, sy = X, Y
            if src & 0xFF == VATT and (w0 | w1): A = Wkr + J; sx = X - A if (anchor >> 2) == 0 else X + A
            elif src & 0xFF == VATT: A = Hk + J; sy = Y - A if (anchor & 3) == 0 else Y + A
            out[(X, Y)] = vac_pix(src, j, shadow[(sx, sy)] if l <= sx < l + Wa and t <= sy < t + Ha else 0)
    return out

def pieces_vac_model(base, shadow, mv, b, k, src, area, **kw):
    """§7.4's layer old with §12.2's vacate (a level or 0x10 at rest, the ramp)"""
    out = pieces_old_model(base, area, mv, b, k, vac=-1, **kw)
    return {q: (vac_pix(src, mv.j(k), shadow[q]) if v == -1 else v) for q, v in out.items()}

def _af_arm(kf):
    LV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15]
    paint = "msg " + batch_hex(bytes([21]) + rect(0, 0, 640, 480) + bytes([2]),
                               *[bytes([21]) + rect(30 + 5 * i + (i % 3), 20 + (i * 7) % 40, 1 + i % 4, 200) + bytes([LV[i % 14]]) for i in range(60)],
                               *[bytes([21]) + rect(20, 30 + 9 * r, 400, 1 + r % 3) + bytes([(r * 5) % 16]) for r in range(20)])
    return ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
            "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS).hex(), "msg " + kf, paint]
def _af_frame(*fills): return "msg " + batch_hex(*[bytes([21]) + rect(*r) + bytes([lv]) for r, lv in fills])
AF_FRAME = _af_frame(((44, 28, 9, 40), 13), ((58, 36, 21, 5), 9), ((0, 0, 3, 3), 1))      # a phone frame under the owner
AF_FRAME2 = _af_frame(((40, 40, 60, 12), 14), ((70, 20, 4, 60), 0))
def _af_grid(hexs, area):
    l, t, w, h = area
    return {(l + c, t + r): int(hexs[r * w + c], 16) for r in range(h) for c in range(w)}
def _af_flat(g, area):
    l, t, w, h = area
    return "".join("%x" % g[(l + c, t + r)] for r in range(h) for c in range(w))
def _af_every(T): return [1000 + 34 * j for j in range(1, T)]
def _af_play(kf, prog, area, wakes, extra=(), between=None, P=(0, 0, 0, 0), lens="R"):
    """PLAY of `prog` at tick 1000 (its present draws step 1), then a wake at each tick of `wakes`, `between[i]` sent before
    wake i; the framebuffer's and the shadow's area before the PLAY and after each present, and the PLAY's rc"""
    l, t, w, h = area
    R = (max(0, l - 3), max(0, t - 3), min(640, l + w + 3) - max(0, l - 3), min(480, t + h + 3) - max(0, t - 3))
    rd = "fpx %d %d %d %d" % area
    sd = "px %d %d %d %d" % area + "\n" + "fpx %d %d %d %d" % R + "\n" + "px %d %d %d %d" % R   # the area, then the ring
    cmds = _af_arm(kf) + [m19(16, prog)] + list(extra) + [rd, sd, "tick 1000", play(0, P=P), "dmg"]
    if lens != "R": cmds[0] = "lens " + lens
    at = sum(1 for c in cmds if c.startswith("msg ")) - 1
    cmds += [rd, sd]
    for i, tk in enumerate(wakes): cmds += list((between or {}).get(i, ())) + [f"tick {tk}", "wake", rd, sd]
    lines = run(cmds)
    reason = dmg([l for l in lines if l.startswith("dmg ")][:1])["refReason"]     # the PLAY's refusal reason (0: taken)
    fpx, px = [l.split()[1] for l in lines if l.startswith("fpx ")], [l.split()[1] for l in lines if l.startswith("px ")]
    ring = [all(fr[i] == pr[i] for i in range(len(fr)) if not (l <= R[0] + i % R[2] < l + w and t <= R[1] + i // R[2] < t + h))
            for fr, pr in zip(fpx[1::2], px[1::2])]
    _AF_RING[:] = [all(ring)]                        # read by _af_ring(): outside the area the panel shows the shadow; this
                                                     # play's alone (AF2: a group's first read took earlier groups' plays)
    return fpx[0::2], px[0::2], reason if rcs(lines)[at] else 0
_AF_RING = []
def _af_ring():
    """the last play kept the panel outside the track's area equal to the shadow at every read (no pixel written past the
    area — the odd Wa's last line a nibble, Ō clamped at Ha); False where no play is unread"""
    ok = bool(_AF_RING) and all(_AF_RING); _AF_RING.clear(); return ok
def _af_want(fb, sh, area, n, model):
    """the model chained from the area before the PLAY: step k from step k - 1, the shadow as read after step k"""
    base, want = _af_grid(fb[0], area), []
    for k in range(1, n + 1):
        out = model(base, _af_grid(sh[k], area), k - 1, k); want.append(_af_flat(out, area)); base = out
    return want
def _af_flow(n, kind=0, src=5, P0=None, **kw):
    """a FLOW segment; its profile at PROF4 unless h1 says otherwise"""
    base = dict(kind=kind, src=src, lvl0=15, lvl1=15, h1=PROF4)
    base.update(kw)
    return seg2(FLOW, n, **base)

def af1_flow_checks(check, kf):
    print("-- AF1: the line profile's P(λ) (§12.3)")
    check("P(λ) at n = 1, NL = 1, n = 2 over 5 lines, n = 128 over 3 lines and n = 3 over 4 lines (written out by hand)",
          [prof_P([77], 3, 9), prof_P([5, 900], 0, 1), [prof_P([0, 4000], i, 5) for i in range(5)],
           [prof_P(list(range(0, 4096, 32)), i, 3) for i in range(3)], [prof_P([0, 3000, 30], i, 4) for i in range(4)]],
          [77, 5, [0, 1000, 2000, 3000, 4000], [0, 2032, 4064], [0, 2000, 2010, 30]])
    print("-- AF1: FLOW layer old (§12.4, axis V) against the text's function, every step")
    A = (40, 30, 33, 24)
    cases = [
        ("a drip profile (n 4 over 17 lines, the last line one pixel), the vacate level 5, G dimming 15 -> 9, linear",
         dict(P=[0, 4095, 1000, 3000], f0=0, f1=30, src=5, lvl1=9, n=6)),
        ("a flat profile (n 1), the vacate 0x10 at rest (r 0), a phone frame written under it after step 2",
         dict(P=[4095], f0=0, f1=24, src=VNEW, n=5, between={1: [AF_FRAME]})),
        ("0x11 attached with a ramp of 3 steps of 6, ease-out, G dimming 15 -> 9 (the vacate not), a frame under it after step 3",
         dict(P=[1000, 4095], f0=0, f1=26, src=VATT | 3 << 8, ease=1, lvl1=9, n=6, between={2: [AF_FRAME2]})),
        ("the carry: f0 9 -> f1 20 (the base holds the lines at f0), 0x10 with r = n",
         dict(P=[2000, 4095, 2000], f0=9, f1=20, src=VNEW | 5 << 8, n=5)),
        ("a table with a hold; f1 32,767 with P 4,095 (the largest offset): O reaches Ha",
         dict(P=[4095], f0=0, f1=32767, src=7, ease=2, tab=[100, 100, 4096], n=3)),
        ("a per-lens track (both left edges even, the right lens's drawn), 0x11 with r 1",
         dict(P=[4095, 0, 4095], f0=0, f1=40, src=VATT | 1 << 8, n=4, areaR=(100, 30, 33, 24))),
    ]
    for what, c in cases:
        n, tab = c["n"], c.get("tab")
        mv = Mover(0, n, c.get("ease", 0), tab, 15, c.get("lvl1", 15))
        sg = _af_flow(n, src=c["src"], lvl1=c.get("lvl1", 15), w0=c["f0"], w1=c["f1"], ease=c.get("ease", 0),
                      table=TAB4 if tab else 0)
        area = c.get("areaR", A)
        pr = prog2(track([sg], NONE, A, areaR=c.get("areaR")), flags=OWN)
        extra = [m19(PROF4, prof(*c["P"]))] + ([m19(TAB4, table(*tab))] if tab else [])
        fb, sh, r = _af_play(kf, pr, area, _af_every(n), extra, c.get("between"))
        if r != 0: check(f"FLOW old, {what}: the PLAY is taken", r, 0); continue
        check(f"FLOW old, {what}: steps 1..{n} equal the text's function (b = d each step); outside the area the shadow",
              (fb[1:], _af_ring()),
              (_af_want(fb, sh, area, n, lambda base, s, b, k: flow_old_model(base, s, area, mv, b, k, c["f0"], c["f1"], c["P"], c["src"])), True))

    print("-- AF1: FLOW layer new (§12.4, axes V and H) against the text's function, every step")
    OSC = [2000, -1500, 3000, -800, 4096]
    cases = [
        ("axis V, an oscillating table (signed), f0 -10 -> f1 30, over a level backdrop, the level 12 -> 6 (14 at E -1,500)", 0,
         dict(P=[4095, 0, 4095], f0=-10, f1=30, back=3, lvl0=12, lvl1=6, tab=OSC)),
        ("axis H over the backdrop `new`, f0 -20 -> f1 20, a frame under it after step 2", 1,
         dict(P=[4095, 1000], f0=-20, f1=20, back=BNEW, lvl1=15, tab=OSC, between={1: [AF_FRAME]})),
        ("axis V per lens (the right lens's area), linear", 0,
         dict(P=[3000, 4095], f0=0, f1=-25, back=1, lvl1=12, tab=None, areaR=(120, 30, 33, 24))),
        ("F past s16 (f0 32,767, f1 -32,768, E -2,048 and -4,096) with P 4,095: O 65,519 and 98,278, past the area — the backdrop alone", 0,
         dict(P=[4095], f0=32767, f1=-32768, back=4, lvl1=15, tab=[-2048, -4096, 4096])),
    ]
    for what, axis, c in cases:
        tab = c["tab"]; n = len(tab) if tab else 5
        sg = _af_flow(n, kind=SRC_NEW, src=0, lvl0=c.get("lvl0", 15), lvl1=c["lvl1"], w0=c["f0"] & 0xFFFF, w1=c["f1"] & 0xFFFF, aux0=axis,
                      ease=2 if tab else 0, table=TAB4 if tab else 0)
        area = c.get("areaR", A)
        pr = prog2(track([sg], c["back"], A, areaR=c.get("areaR")), flags=OWN)
        extra = [m19(PROF4, prof(*c["P"]))] + ([m19(TAB4, table(*tab))] if tab else [])
        fb, sh, r = _af_play(kf, pr, area, _af_every(n), extra, c.get("between"))
        if r != 0: check(f"FLOW new, {what}: the PLAY is taken", r, 0); continue
        want = []
        for k in range(1, n + 1):
            e = _E(2 if tab else 0, n, k, tab)
            s = _af_grid(sh[k], area)
            before = dict(s) if c["back"] == BNEW else {q: c["back"] for q in s}
            want.append(_af_flat(flow_new_model(s, before, area, axis, flow_F(c["f0"], c["f1"], e), c["P"],
                                                c.get("lvl0", 15) + _mul12(c["lvl1"] - c.get("lvl0", 15), e)), area))
        check(f"FLOW new, {what}: steps 1..{n} equal the text's function; outside the area the shadow", (fb[1:], _af_ring()), (want, True))

def af1_shrink_checks(check, kf, old=False):
    print("-- AF1: SHRINK with the vacate, the carry, the row profile and the quiver (§12.2, §12.5), every step"
          + (" — C3's pixel-at-a-time writer forced (the host door)" if old else ""))
    B = (60, 40, 37, 23)
    Q = [500, 500, 1000, 1000, 1000, 2000, 2000, 2000, 2000, 4096]           # flat runs of 1, 2 and 3 (two runs of 1..)
    cases = [
        ("columns 37 -> 5, 0x10 with a ramp of 2, a frame under it after step 1", dict(w0=37, w1=5, src=VNEW | 2 << 8, between={0: [AF_FRAME]})),
        ("columns 37 -> 3, 0x11 anchor left, G dimming 15 -> 9", dict(w0=37, w1=3, src=VATT, lvl1=9)),
        ("columns 37 -> 3, 0x11 anchor right with a ramp of 2", dict(w0=37, w1=3, src=VATT | 2 << 8, anchor=8)),
        ("rows 23 -> 4, 0x11 anchor top", dict(h0=23, h1=4, src=VATT)),
        ("rows 23 -> 4, 0x11 anchor bottom, a frame under it after step 3", dict(h0=23, h1=4, src=VATT, anchor=2, between={2: [AF_FRAME]})),
        ("a bell row profile (0, 4095, 0), columns to 0, the level 4, the centre anchor", dict(w0=37, w1=0, src=4, opt=2, P=[0, 4095, 0], anchor=4)),
        ("a ramp row profile (0 -> 4095) clamped at Wa, 0x11 left: the new screen's edge bows", dict(w0=30, w1=6, src=VATT, opt=2, P=[0, 4095])),
        ("the carry (opt bit 0): the base at w0 20 of 37, 0x10", dict(w0=20, w1=4, src=VNEW, opt=1)),
        ("the carry and a profile (opt bits 0 and 1), the level 3", dict(w0=25, w1=2, src=3, opt=3, P=[4095, 0, 2048])),
        ("the quiver dxL 5 at flat runs of 1, 2 and 3 (two runs in one table), 0x11 left, [WAIT 2, SHRINK 10, WAIT 2]",
         dict(w0=37, w1=3, src=VATT, dxL=5, tab=Q, pre=2, post=2)),
        ("dxL 0 at the same table: no quiver", dict(w0=37, w1=3, src=VATT, tab=Q, pre=2, post=2)),
    ]
    for what, c in cases:
        tab, pre, post = c.get("tab"), c.get("pre", 0), c.get("post", 0)
        n = len(tab) if tab else 5
        mv = Mover(pre, n, 2 if tab else 1, tab, 15, c.get("lvl1", 15))
        sg = seg2(SHRINK, n, ease=2 if tab else 1, table=TAB4 if tab else 0, src=c["src"], lvl0=15, lvl1=c.get("lvl1", 15),
                  w0=c.get("w0", 0), w1=c.get("w1", 0), h0=c.get("h0", 0), h1=c.get("h1", 0), anchor=c.get("anchor", 0),
                  opt=c.get("opt", 0), aux0=PROF4 if c.get("P") else 0, dxL=c.get("dxL", 0), dxR=c.get("dxL", 0))
        segs = ([seg2(WAIT, pre)] if pre else []) + [sg] + ([seg2(WAIT, post)] if post else [])
        T = pre + n + post
        extra = ([m19(PROF4, prof(*c["P"]))] if c.get("P") else []) + ([m19(TAB4, table(*tab))] if tab else [])
        fb, sh, r = _af_play(kf, prog2(track(segs, NONE, B), flags=OWN), B, _af_every(T), (["shrinkold 1"] if old else []) + extra,
                             c.get("between"))
        if r != 0: check(f"SHRINK, {what}: the PLAY is taken", r, 0); continue
        check(f"SHRINK, {what}: steps 1..{T} equal the text's function; outside the area the shadow", (fb[1:], _af_ring()),
              (_af_want(fb, sh, B, T, lambda base, s, b, k: shrink2_model(base, s, B, mv, b, k, c.get("w0", 0), c.get("w1", 0),
                                                                           c.get("h0", 0), c.get("h1", 0), c.get("anchor", 0),
                                                                           c["src"], (c.get("opt", 0) & 1) == 1, c.get("P"),
                                                                           c.get("dxL", 0))), True))
    if old: return
    print("-- AF1: PIECES layer old with the vacate 0x10 and its ramp (§12.2), every step")
    A = (41, 30, 57, 45)
    for what, kw, n, between in (
            ("uniform, 0x10 at rest (r 0), a frame under it after step 2", dict(model=0, gw=1, gh=1, dx=13, dy=-9, src=VNEW, lvl1=7), 6, {1: [AF_FRAME]}),
            ("radial 4x3, 0x10 with r = n (5)", dict(model=1, gw=4, gh=3, x=60, y=50, src=VNEW | 5 << 8), 5, None),
            ("random slices, 0x10 with r 1", dict(model=2, gw=1, gh=9, dx=40, seed=77, src=VNEW | 1 << 8), 6, None)):
        mv = Mover(0, n, 0, None, 15, kw.get("lvl1", 15))
        sg = seg2(PIECES, n, kind=0, src=kw["src"], xL=kw.get("x", 0), xR=kw.get("x", 0), y=kw.get("y", 0), dxL=kw.get("dx", 0),
                  dxR=kw.get("dx", 0), dy=kw.get("dy", 0), lvl0=15, lvl1=kw.get("lvl1", 15), h0=kw.get("seed", 0), w1=4096,
                  aux0=kw["gw"] | (kw["gh"] << 8), aux1=kw["model"])
        fb, sh, r = _af_play(kf, prog2(track([sg], NONE, A), flags=OWN), A, _af_every(n), (), between)
        if r != 0: check(f"PIECES layer old, {what}: the PLAY is taken", r, 0); continue
        g = {k_: kw[k_] for k_ in ("gw", "gh", "model")}
        g.update({k2: kw[k1] for k1, k2 in (("x", "x"), ("y", "y"), ("dx", "dx"), ("dy", "dy"), ("seed", "seed")) if k1 in kw})
        check(f"PIECES layer old, {what}: steps 1..{n} equal the text's function; outside the area the shadow", (fb[1:], _af_ring()),
              (_af_want(fb, sh, A, n, lambda base, s, b, k: pieces_vac_model(base, s, mv, b, k, kw["src"], A, **g)), True))

def af1_map_checks(check, kf):
    print("-- AF1: the column map against C3's pixel-at-a-time writer (§12.5)")
    lines = run(["lens R", "shrinkdiff 7 3000", "shrinkdiff 1234 3000"])
    d = [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("shrinkdiff ")]
    check("the host differential, two seeds of 3,000 rows each (random areas with odd and even l and Wa, every anchor, sizes"
          " W(k) <= W(b) <= Wa, random G and rows): no byte different, and odd l, odd Wa and odd edges all met",
          [(x[0], x[1], x[3] > 300, x[4] > 300, x[5] > 300) for x in d], [(3000, 0, True, True, True)] * 2)
    af1_shrink_checks(check, kf, old=True)
    print("-- AF1: C3's SHRINK cases twice — the map, then the old writer forced: the same framebuffer at every step")
    B = (60, 40, 37, 23)
    same = []
    for (w0, w1, h0, h1) in ((37, 9, 0, 0), (37, 0, 23, 0), (30, 12, 20, 7), (37, 1, 0, 0), (37, 36, 0, 0)):
        for anchor in (0x0, 0x5, 0xA, 0x9, 0x6):
            pr = prog2(track([seg2(SHRINK, 5, ease=1, src=11, lvl0=15, lvl1=9, h0=h0, h1=h1, w0=w0, w1=w1, anchor=anchor)], NONE, B), flags=OWN)
            a, _, ra = _af_play(kf, pr, B, _af_every(5))
            o, _, ro = _af_play(kf, pr, B, _af_every(5), ["shrinkold 1"])
            same.append((ra, ro, a == o))
    check("25 programs (W 1 and Wa - 1 among them, every anchor pair): taken, and the two writers' pictures equal",
          same, [(0, 0, True)] * 25)

def af1_after_checks(check, kf):
    print("-- AF1: §12.8 — a later track that waits out the move")
    A = (40, 30, 33, 24)
    L = (50, 34, 12, 10)                                               # inside A: it meets the in-place track
    mvF = Mover(2, 4, 0, None, 15, 15)
    fl = [seg2(WAIT, 2), _af_flow(4, src=6, w0=0, w1=30)]
    def later(w, pref0=0): return track([seg2(WAIT, w, pref0=pref0), seg2(FILL, 3, kind=12)], 2, L)
    def model(base, s, b, k):
        out = flow_old_model(base, s, A, mvF, b, k, 0, 30, [4095, 1000], 6)
        if k > 6: out.update({(x, y): 12 for x in range(L[0], L[0] + L[2]) for y in range(L[1], L[1] + L[3])})
        return out
    ext = [m19(PROF4, prof(4095, 1000))]
    fb, sh, r = _af_play(kf, prog2(track(fl, NONE, A), later(6), flags=OWN), A, _af_every(9), ext)
    check("over FLOW old [WAIT 2, FLOW 4] (s_e 6), a FILL track waiting exactly 6 steps: taken; it paints nothing — no"
          " backdrop, no state — at steps 1..6 and from 7 on as §5.4 says", (r, fb[1:] if r == 0 else None),
          (0, _af_want(fb, sh, A, 9, model) if r == 0 else None))
    _, _, r5 = _af_play(kf, prog2(track(fl, NONE, A), later(5), flags=OWN), A, [], ext)
    _, _, rp6 = _af_play(kf, prog2(track(fl, NONE, A), later(1, pref(13, 0)), flags=OWN), A, [], ext, P=(6, 0, 0, 0))
    _, _, rp5 = _af_play(kf, prog2(track(fl, NONE, A), later(1, pref(13, 0)), flags=OWN), A, [], ext, P=(5, 0, 0, 0))
    check("waiting s_e - 1 steps: 12; s_e reached by a substituted WAIT (pref 13, P0 6) taken and P0 5 refused 12",
          (r5, rp6, rp5), (12, 0, 12))
    import random
    rnd = random.Random(12)
    full, _, _ = _af_play(kf, prog2(track(fl, NONE, A), later(6), flags=OWN), A, _af_every(9), ext)
    ok = True
    for trial in range(5):
        sub = sorted(rnd.sample(_af_every(9), rnd.randint(1, 7)))
        if _af_every(9)[-1] not in sub: sub.append(_af_every(9)[-1])
        part, _, _ = _af_play(kf, prog2(track(fl, NONE, A), later(6), flags=OWN), A, sub, ext)
        ok &= part[-1] == full[-1] and all(part[i + 2] == full[min(9, 1 + (tk - 1000) // 34)] for i, tk in enumerate(sub))
    check("a fold across s_e: 5 random schedules (steps passed over on both sides of 6) draw the every-step picture at each"
          " step they draw", ok, True)
    B = (60, 40, 37, 23)
    rs = [_af_play(kf, prog2(track([seg2(WAIT, 1), seg2(SHRINK, 5, src=VNEW, lvl0=15, lvl1=15, w0=37, w1=0)], NONE, B),
                             track([seg2(WAIT, w), seg2(FILL, 2, kind=3)], 1, (70, 45, 10, 8)), flags=OWN), B, [])[2] for w in (6, 5)]
    A2 = (41, 30, 57, 45)
    pc = seg2(PIECES, 4, kind=0, src=3, dxL=13, dxR=13, lvl0=15, lvl1=15, w1=4096, aux0=0x0101)
    rs += [_af_play(kf, prog2(track([pc], NONE, A2), track([seg2(WAIT, w), seg2(FILL, 2, kind=3)], 1, (50, 40, 9, 9)), flags=OWN),
                    A2, [])[2] for w in (4, 3)]
    check("over SHRINK (s_e 1 + 5) and PIECES layer old (s_e 4): waiting s_e taken, s_e - 1 refused 12", rs, [0, 12, 0, 12])
    pr = prog2(track(fl, NONE, A), track([seg2(WAIT, 6), seg2(FILL, 2, kind=2)], 2, (60, 40, 60, 30)),
               track([seg2(FILL, 2, kind=1)], NONE, (100, 60, 10, 8)), flags=OWN)
    check("a none-backdrop track lying inside a waiting track (and in no other that paints its whole area) is refused 2",
          _af_play(kf, pr, A, [], ext)[2], 2)
    # AF1X (the sweep's damage_effects.c 635 with the call kept): over a STILL in-place track no later track waits. The
    # none-backdrop track lies inside the level track alone (inside the in-place one too, that one held it by itself and
    # the rule's answer for the level track went unread), and the level track paints its backdrop from step 1.
    still = [seg2(WAIT, 2), _af_flow(4, src=6, w0=9, w1=9)]
    check("a track over a still in-place track is not a waiting track (paints its whole area): FLOW with f1 = f0 under a"
          " level track holding a none-backdrop one, taken", _af_play(kf, prog2(track(still, NONE, A),
                                                                         track([seg2(WAIT, 7), seg2(FILL, 2, kind=2)], 2, (60, 40, 60, 30)),
                                                                         track([seg2(FILL, 2, kind=1)], NONE, (100, 60, 10, 8)), flags=OWN), A, [], ext)[2], 0)
    fb, _, r = _af_play(kf, prog2(track(still, NONE, A), later(6), flags=OWN), A, _af_every(3), ext)
    check("over FLOW old with f1 = f0 a FILL track with 6 leading WAIT steps (s_e 6) is drawn at steps 1..3: its whole area"
          " the FILL's state at j = 0 (level 12, §5.4: before its first non-WAIT segment)",
          (r, [{_af_grid(fb[k], A)[(x, y)] for x in range(L[0], L[0] + L[2]) for y in range(L[1], L[1] + L[3])}
               for k in (1, 2, 3)] if r == 0 else None), (0, [{12}] * 3))

def af1_refusal_checks(check, kf):
    print("-- AF1: the walk's 5s, the values' 12s, in §12.9's order, each case reaching its own check alone")
    A = (40, 30, 34, 24)
    B = (60, 40, 37, 23)
    setup = _af_arm(kf) + [m19(PROF4, prof(4095, 1000, 2000)), m19(1040, bytes([0, 0, 1, 0])), m19(0x3FFF, bytes([3, 0, 1, 0])),
                           m19(1050, prof(*range(129))), m19(1120, prof(5, 6, z=1)), m19(1130, prof(5, 4096)),
                           m19(1140, prof(4095, 0)), m19(1150, prof(*range(0, 4096, 32))), m19(TAB4, table(3000, 2000, 1000, 4096)),
                           m19(TAB4 + 8, table(100, 200, 300, 4096)),
                           "cachetail 0 " + prof(4095, 1000).hex(), "cachetail 8 " + prof(4095, 1000).hex()]
    def plays(progs, P=(0, 0, 0, 0)):
        cmds = list(setup)
        for pr in progs: cmds += [close(0xFF), m19(16, pr), play(0, P=P), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-3 * len(progs) + 2::3]
        return [x["refReason"] if rc else 0 for rc, x in zip(r, d)]
    def FL(n=4, back=NONE, area=A, flags=OWN, areaR=None, **kw):
        base = dict(kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w0=0, w1=20)
        base.update(kw)
        return prog2(track([seg2(FLOW, n, **base)], back, area, areaR=areaR), flags=flags)
    def SH(n=4, perlens=None, areaR=None, **kw):
        base = dict(src=0, lvl0=15, lvl1=15, w0=37, w1=5)
        base.update(kw)
        return prog2(track([seg2(SHRINK, n, **base)], NONE, B, areaR=areaR, perlens=perlens), flags=OWN)
    def PO(**kw):
        base = dict(kind=0, src=3, dxL=10, dxR=10, lvl0=15, lvl1=15, w1=4096, aux0=0x0101, aux1=0)
        base.update(kw)
        return prog2(track([seg2(PIECES, 4, **base)], NONE, A), flags=OWN)
    cases = [
        ("FLOW old and new taken (the base programs)", [FL(), FL(kind=SRC_NEW, src=0, back=3)], [0, 0]),
        ("verb 9 (above 8, BURN's, on this bit-16 build) 5", [prog2(track([seg2(9, 4)], NONE, A), flags=OWN)], [5]),
        ("FLOW kind 1, 2, 3 each 5", [FL(kind=1), FL(kind=2), FL(kind=3)], [5, 5, 5]),
        ("each field FLOW does not use (xL, y, dxL, dy, h0, aux1, anchor) 5", [FL(xL=2, xR=2), FL(y=1), FL(dxL=1, dxR=1), FL(dy=1),
                                                                             FL(h0=1), FL(aux1=1), FL(anchor=1)], [5] * 7),
        ("an opt bit 5; aux0 bits 1-15 5", [FL(opt=1), FL(opt=0x80), FL(aux0=2), FL(aux0=0x8000)], [5, 5, 5, 5]),
        ("FLOW without OWN (kind 0 and kind 4) 5", [FL(flags=0), FL(kind=SRC_NEW, src=0, back=3, flags=0)], [5, 5]),
        ("FLOW old over a level backdrop 5; its falling table 5 (kind 4 with the same table taken)",
         [FL(back=3), FL(ease=2, table=TAB4), FL(kind=SRC_NEW, src=0, back=3, ease=2, table=TAB4)], [5, 5, 0]),
        ("the profile: n 129, the reserved byte, an entry 4,096, the record past the cache 5; an entry 4,095 and n 128 taken",
         [FL(h1=1050), FL(h1=1120), FL(h1=1130), FL(h1=0x3FFF), FL(h1=1140), FL(h1=1150)], [5, 5, 5, 5, 0, 0]),
        # AF1X: n 0 in a run of its own, after the cases above — with the profile's checks removed its PLAY is taken and
        # the present's paint reads far outside the cache, which ends the harness; the comparison above fails first
        ("the profile: n 0 5", [FL(h1=1040)], [5]),
        # AF1X (the sweep's damage_motion.c 658): the profile's bound at the cache's end — `cachetail` (setup) plants a
        # well-formed profile at byte 65,536, the 64-KiB cache's end (off4 16,384: only `size - at < 2` refuses there),
        # and 8 bytes past it (off4 16,386: `size - at` wraps, only `at > size` refuses); FLOW's h1 and SHRINK's aux0
        ("a profile whose record starts at the cache's end or past it 5, whatever lies there (FLOW, SHRINK)",
         [FL(h1=16384), FL(h1=16386), SH(opt=2, aux0=16384), SH(opt=2, aux0=16386)], [5, 5, 5, 5]),
        ("FLOW old on axis H 12; an odd left edge on axis V 12 (kind 0, kind 4, the right lens only); axis H kind 4 at an odd edge taken",
         [FL(aux0=1), FL(area=(41, 30, 33, 24)), FL(kind=SRC_NEW, src=0, back=3, area=(41, 30, 33, 24)),
          FL(area=(40, 30, 33, 24), areaR=(43, 30, 33, 24)), FL(kind=SRC_NEW, src=0, back=3, aux0=1, area=(41, 30, 33, 24))],
         [12, 12, 12, 12, 0]),
        ("kind 0's f0 < 0, f1 < f0 12; f0 = f1 taken", [FL(w0=0xFFF0, w1=20), FL(w0=30, w1=20), FL(w0=20, w1=20)], [12, 12, 0]),
        ("FLOW's src: a level with a ramp byte, 0x10 with r past n, v 0x12, kind 4 not 0 — 12; 0x11 with r = n taken",
         [FL(src=5 | 1 << 8), FL(src=VNEW | 5 << 8), FL(src=0x12), FL(kind=SRC_NEW, src=VNEW, back=3), FL(src=VATT | 4 << 8)],
         [12, 12, 12, 12, 0]),
        ("an eased level past 15 12", [FL(lvl1=16)], [12]),
        ("SHRINK: opt bits 2-7 5, aux0 without opt bit 1 5, aux1 5, y 5, a profile past the cache 5",
         [SH(opt=4), SH(opt=0x80), SH(aux0=PROF4), SH(aux1=1), SH(y=1), SH(opt=2, aux0=0x3FFF)], [5, 5, 5, 5, 5, 5]),
        ("SHRINK: a profile with the height scaled 12, with the width unscaled 12; with the width scaled taken",
         [SH(opt=2, aux0=PROF4, h0=23, h1=3), SH(opt=2, aux0=PROF4, w0=0, w1=0, h0=23, h1=3), SH(opt=2, aux0=PROF4)], [12, 12, 0]),
        ("SHRINK 0x11: both axes scaled 12, no axis scaled 12, the centre anchor 12, rows at anchor 1 12; left, right, top, bottom taken",
         [SH(src=VATT, h0=23, h1=3), SH(src=VATT, w0=0, w1=0), SH(src=VATT, anchor=4), SH(src=VATT, w0=0, w1=0, h0=23, h1=2, anchor=1),
          SH(src=VATT), SH(src=VATT, anchor=8), SH(src=VATT, w0=0, w1=0, h0=23, h1=2), SH(src=VATT, w0=0, w1=0, h0=23, h1=2, anchor=2)],
         [12, 12, 12, 12, 0, 0, 0, 0]),
        ("SHRINK's quiver: dxL 64 12, dxL -1 12, dxL 3 without 0x11 12, dxR on a per-lens track 12; dxL 63 with 0x11 taken",
         [SH(src=VATT, dxL=64, dxR=64), SH(src=VATT, dxL=-1, dxR=-1), SH(dxL=3, dxR=3), SH(src=VATT, dxL=2, dxR=1, areaR=B),
          SH(src=VATT, dxL=63, dxR=63)], [12, 12, 12, 12, 0]),
        ("SHRINK's src: v 0x12 12, a level with a ramp byte 12, 0x10 with r past n 12; 0x10 r = n taken",
         [SH(src=0x12), SH(src=3 | 1 << 8), SH(src=VNEW | 5 << 8), SH(src=VNEW | 4 << 8)], [12, 12, 12, 0]),
        ("PIECES layer old: 0x11 12, 0x10 with r past n 12, a level with a ramp byte 12; 0x10 r = n taken; layer new 0x10 12",
         [PO(src=VATT), PO(src=VNEW | 5 << 8), PO(src=3 | 2 << 8), PO(src=VNEW | 4 << 8),
          prog2(track([seg2(PIECES, 4, kind=SRC_NEW, src=VNEW, dxL=10, dxR=10, lvl0=15, lvl1=15, w0=4096, w1=0, aux0=0x0101)], 2, A), flags=OWN)],
         [12, 12, 12, 0, 12]),
        ("a later track over moving FLOW old that does not wait 12; over FLOW old with f1 = f0 taken",
         [prog2(track([seg2(FLOW, 4, kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w1=20)], NONE, A), track([seg2(FILL, 2, kind=3)], 1, (50, 34, 8, 8)), flags=OWN),
          prog2(track([seg2(FLOW, 4, kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w0=9, w1=9)], NONE, A), track([seg2(FILL, 2, kind=3)], 1, (50, 34, 8, 8)), flags=OWN)],
         [12, 0]),
        ("the order: aux0 bit 1 with an odd left edge 5 (the walk first); f1 < f0 with a none-backdrop track in a waiting one 2",
         [FL(aux0=2, area=(41, 30, 33, 24)),
          prog2(track([seg2(WAIT, 2), seg2(FLOW, 4, kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w0=30, w1=20)], NONE, A),
                track([seg2(WAIT, 6), seg2(FILL, 2, kind=2)], 2, (60, 40, 60, 30)), track([seg2(FILL, 2, kind=1)], NONE, (100, 60, 10, 8)), flags=OWN)],
         [5, 2]),
        # AF1X (AFR1 a, note 1): the none-backdrop rule (2) asks §12.8's rule of track 0 before the values refuse a segment of
        # 0 steps (12); track 0 is no later track, so it holds a none-backdrop track inside it whatever its leading WAITs
        ("the order: track 0 [WAIT 1, FLOW of 0 steps] (literal, and by pref 13 with P0 0) holding a none-backdrop track inside"
         " it 12, not 2",
         [prog2(track([seg2(WAIT, 1), seg2(FLOW, 0, kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w0=0, w1=20)], NONE, A),
                track([seg2(FILL, 2, kind=1)], NONE, (50, 34, 8, 8)), flags=OWN),
          prog2(track([seg2(WAIT, 1), seg2(FLOW, 4, kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w0=0, w1=20, pref0=pref(13, 0))], NONE, A),
                track([seg2(FILL, 2, kind=1)], NONE, (50, 34, 8, 8)), flags=OWN)],
         [12, 12]),
    ]
    for what, progs, want in cases: check(f"{what}", plays(progs), want)
    print("-- AF1: the profile is in the read range (§12.3, §5.6)")
    def inst_after(write):
        lines = run(setup + [m19(16, FL(n=20)), "tick 1000", play(0), "tick 1034", write, "inst 0"])
        return [int(l.split()[2]) for l in lines if l.startswith("inst ")][-1]
    lines_n1 = [m19(1200, prof(4000))]
    def inst_n1(write):
        lines = run(setup + lines_n1 + [m19(16, FL(n=20, h1=1200)), "tick 1000", play(0), "tick 1034", write, "inst 0"])
        return [int(l.split()[2]) for l in lines if l.startswith("inst ")][-1]
    check("a cache write over the profile closes the instance (empty); a write just past a one-entry profile (its 4-B"
          " record's end) leaves it drawing", (inst_after(m19(PROF4, prof(4095, 1000, 2000))), inst_n1(m19(1201, bytes(4)))), (0, 1))

def af1_budget_checks(check, kf):
    print("-- AF1: the step budget's terms (§12.9): FLOW 3·A + 64·NL, SHRINK with a profile 13·A + 64·Ha")
    def one(pr, extra=()):
        lines = run(_af_arm(kf) + [m19(PROF4, prof(4095, 1000))] + list(extra) + [m19(16, pr), play(0), "dmg", "cost 0"])
        r = rcs(lines)[-1]
        return (dmg(lines)["refReason"] if r else 0), [int(l.split()[2]) for l in lines if l.startswith("cost ")][-1]
    A = (40, 30, 33, 24)
    FLO = lambda **kw: seg2(FLOW, 4, kind=0, src=5, lvl0=15, lvl1=15, h1=PROF4, w1=20, **kw)
    FLN = lambda **kw: seg2(FLOW, 4, kind=SRC_NEW, lvl0=15, lvl1=15, h1=PROF4, w1=20, **kw)
    got = [one(prog2(track([FLO()], NONE, A), flags=OWN)), one(prog2(track([FLN()], 3, A), flags=OWN)),
           one(prog2(track([FLN(aux0=1)], 3, (41, 30, 33, 24)), flags=OWN)),
           one(prog2(track([seg2(SHRINK, 4, lvl0=15, lvl1=15, w0=33, w1=5, opt=2, aux0=PROF4)], NONE, A), flags=OWN)),
           one(prog2(track([seg2(SHRINK, 4, lvl0=15, lvl1=15, w0=33, w1=5)], NONE, A), flags=OWN))]
    Aa = 33 * 24
    check("kept C: FLOW old 1,024 + 3A + 64·17; FLOW new over a level 1,024 + A + 3A + 64·17; axis H 1,024 + A + 3A + 64·24;"
          " SHRINK with a profile 1,024 + 13A + 64·24; without it 1,024 + 13A",
          got, [(0, 1024 + 3 * Aa + 64 * 17), (0, 1024 + 4 * Aa + 64 * 17), (0, 1024 + 4 * Aa + 64 * 24),
                (0, 1024 + 13 * Aa + 64 * 24), (0, 1024 + 13 * Aa)])
    # one instance at the cap exactly and one unit over: the in-place track at the left (x < 64), six full FLOW new tracks
    # (axis H, 576 x 480) and one sized to the remainder beside it — eight tracks, none meeting the in-place one
    def C_new(w, h, ax): return 1024 + 4 * w * h + 64 * ((w + 1) >> 1 if ax == 0 else h)
    FULL, rest = C_new(576, 480, 1), {}
    for h in range(1, 481):
        for w in range(1, 577):
            for ax in (0, 1): rest.setdefault(C_new(w, h, ax), (w, h, ax))
    def program(first, C1, over):
        for h1 in range(480, 0, -1):
            for w1 in range(64, 5, -1):
                need = 8000000 + over - C1(w1, h1) - 6 * FULL
                if need in rest:
                    w, h, ax = rest[need]
                    return prog2(first((0, 0, w1, h1), w1), *[track([FLN(aux0=1)], 3, (64, 0, 576, 480))] * 6,
                                 track([FLN(aux0=ax)], 3, (64, 0, w, h)), flags=OWN)
    for name, first, C1 in (
            ("FLOW old", lambda a, w1: track([FLO()], NONE, a), lambda w1, h1: 1024 + 3 * w1 * h1 + 64 * ((w1 + 1) >> 1)),
            ("SHRINK with a profile", lambda a, w1: track([seg2(SHRINK, 4, lvl0=15, lvl1=15, w0=w1, w1=5, opt=2, aux0=PROF4)], NONE, a),
             lambda w1, h1: 1024 + 13 * w1 * h1 + 64 * h1)):
        ex, ov = one(program(first, C1, 0)), one(program(first, C1, 1))
        check(f"{name} beside seven FLOW new tracks: a sum of exactly 8,000,000 taken (its kept cost 8,000,000), one unit"
              " over 12", (ex, ov[0]), ((0, 8000000), 12))

def af1_caps_checks(check, kf):
    print("-- AF1, AF2: the capability bits (§12.10)")
    check("features answers 0x11fdff: bits 14 (FLOW), 15 (the squeeze), 16 (BURN) and 20 (the decay backdrop, AF2b) beside"
          " C4's 0x3dff", [l for l in run(["lens R", "features"]) if l.startswith("features ")], ["features %d" % 0x11FDFF])

# ---- ANIM AF2 (Damage FIRMWARE.md §12.6, §12.9, §12.10, §12.12): BURN (verb 8, bit 16) — the screen burning away from the
# bottom up, behind Fire — written from the contract text, never from the C ----
BURN = 8
def _burn(n, src=5, y=0, dy=20, h0=0, h1=PROF4, hot=15, tip=5, sc=3, em=11, dens=24, ch=0, Tmax=6, kwd=2, S=3, fl=2, w1z=0, **kw):
    """a BURN segment (§12.6): w0 the hot, tip, scorch and ember levels (bits 0-3, 4-7, 8-11, 12-15); w1 the ember density
    (bits 0-7) and the char level (8-11; w1z puts bits 12-15); aux0 Tmax and kw; aux1 S and fl"""
    return seg2(BURN, n, src=src, y=y, dy=dy, h0=h0, h1=h1, w0=hot | tip << 4 | sc << 8 | em << 12, w1=dens | ch << 8 | w1z << 12,
                aux0=Tmax | kwd << 8, aux1=S | fl << 8, **kw)
def _burn_of(p, n, **kw):
    """the segment of the parameters `p` (the model's names)"""
    return _burn(n, src=p["src"], y=p["y"], dy=p["dy"], h0=p.get("h0", 0), hot=p["hot"], tip=p["tip"], sc=p["sc"], em=p["em"],
                 dens=p["dens"], ch=p["ch"], Tmax=p["Tmax"], kwd=p["kw"], S=p["S"], fl=p["fl"], opt=p.get("opt", 0), **kw)
_HEXV = {c: int(c, 16) for c in "0123456789abcdef"}
def _rows_of(hexs, area): return [[_HEXV[c] for c in hexs[q * area[2]:(q + 1) * area[2]]] for q in range(area[3])]
def _ndiff(rows, hexs):
    """how many pixels of a read differ from the model's rows"""
    return sum(a != b for a, b in zip("".join("%x" % v for row in rows for v in row), hexs))

def burn_paint(rows, shadow, area, j, e, p, sigma):
    """§12.6's paint at the segment's local step j (ease value e) over `rows` (the area as the panel holds it, a list of rows of
    levels, changed in place) with the shadow's rows at that step. Lines are column pairs, λ = (x - l) >> 1, NL = (Wa + 1) >> 1;
    rows count up from the area's bottom row, d = t + Ha - 1 - Y; φ = ⌊j / fl⌋; h_λ = y + ((dy·e + 2048) >> 12) + R(λ);
    T_κ = H3(σ, κ, φ) mod (Tmax + 1), T_λ = (T_κ·(kw - ν) + T_(κ+1)·ν) / kw (0 when Tmax = 0); below d < h - S (§12.2's source),
    scorch h - S <= d < h (the ember level when H3(σ, 0x01000000 + ((Y - t) << 12) + λ, φ) & 0xFF < the density), flame
    h <= d < h + T ((hot·(T - u) + tip·u) / T), char h + T <= d < h + Tmax, above d >= h + Tmax not painted"""
    l, t, Wa, Ha = area
    NL = (Wa + 1) >> 1
    H, phi, Tmax, kw, S = p["y"] + ((p["dy"] * e + 2048) >> 12), j // p["fl"], p["Tmax"], p["kw"], p["S"]
    knot = {}
    def Tk(k):
        if k not in knot: knot[k] = H3(sigma, k, phi) % (Tmax + 1)
        return knot[k]
    for lam in range(NL):
        h = H + prof_P(p["P"], lam, NL)
        if Tmax == 0: T = 0
        else: k, nu = divmod(lam, kw); T = (Tk(k) * (kw - nu) + Tk(k + 1) * nu) // kw
        cs = [c for c in (2 * lam, 2 * lam + 1) if c < Wa]
        for d in range(min(h + Tmax, Ha)):
            q = Ha - 1 - d                                                    # Y - t
            row = rows[q]
            if d < h - S:
                for c in cs: row[c] = vac_pix(p["src"], j, shadow[q][c])
                continue
            if d < h: lv = p["em"] if (H3(sigma, 0x01000000 + (q << 12) + lam, phi) & 0xFF) < p["dens"] else p["sc"]
            elif d < h + T: u = d - h; lv = (p["hot"] * (T - u) + p["tip"] * u) // T
            else: lv = p["ch"]
            for c in cs: row[c] = lv
    return rows

def _burn_want(fb, sh, area, mv, p, sigma, T, back=NONE):
    """each step 1..T: the model chained from the area before the PLAY (the panel keeps what the instance found there; a level
    backdrop is painted first at every step), the shadow as read after that step"""
    rows, out = _rows_of(fb[0], area), []
    for k in range(1, T + 1):
        if back != NONE: rows = [[back] * area[2] for _ in range(area[3])]
        out.append(_ndiff(burn_paint(rows, _rows_of(sh[k], area), area, mv.j(k), mv.e(k), p, sigma), fb[k]))
    return out

AF2_P = dict(src=6, y=2, dy=30, P=[0, 5, 2, 8], hot=15, tip=5, sc=3, em=11, dens=60, ch=1, Tmax=9, kw=3, S=4, fl=2, h0=0x0F0F,
             opt=0x80, n=6)
def _af2_prog(c, A=(40, 30, 34, 40)):
    """the program, its area on the right lens, its extra setup and its Mover for an AF2 paint case"""
    n, tab, pre, post = c["n"], c.get("tab"), c.get("pre", 0), c.get("post", 0)
    sg = _burn_of(c, n, ease=c.get("ease", 0), table=TAB4 if tab else 0)
    segs = ([seg2(WAIT, pre)] if pre else []) + [sg] + ([seg2(WAIT, post)] if post else [])
    area = c.get("area", A)
    pr = prog2(track(segs, c.get("back", NONE), area, areaR=c.get("areaR")), flags=OWN)
    extra = [m19(PROF4, prof(*c["P"]))] + ([m19(TAB4, table(*tab))] if tab else [])
    return pr, c.get("areaR", area), extra, Mover(pre, n, c.get("ease", 0), tab), pre + n + post

def af2_burn_checks(check, kf):
    print("-- AF2: BURN's paint (§12.6) against the text's function, every step; outside the area the shadow")
    cases = [
        ("the five bands over a ragged edge (n 4 over 17 lines), fl 2 across φ's boundaries, the seed mixed with the tag (opt"
         " bit 7), the level 6 below", {}),
        ("embers at density 255, fl 1, the seed alone (h0 0xBEEF, opt 0)", dict(dens=255, fl=1, h0=0xBEEF, opt=0)),
        ("embers at density 0 (the scorch level only), S 7", dict(dens=0, S=7)),
        ("S 0 (no scorch band); Tmax 0 with kw 0 (no tongues, no char band)", dict(S=0, Tmax=0, kw=0)),
        ("kw 1 (a knot every line)", dict(kw=1)),
        ("kw 40, past NL 17 (one knot pair across the area)", dict(kw=40)),
        ("the below source 0x10 with a ramp of 3 over 6 steps, ease-out, a phone frame under it after step 2",
         dict(src=VNEW | 3 << 8, ease=1, between={1: [AF_FRAME]})),
        ("0x10 at rest between WAITs [WAIT 2, BURN 4, WAIT 2]: j 0 before (h = y + R, the bands painted), n after",
         dict(src=VNEW, n=4, pre=2, post=2)),
        ("a table with a hold (300, 300, 2000, 4096): the ease never falls", dict(n=4, ease=2, tab=[300, 300, 2000, 4096])),
        ("per lens: the right lens's area (100, 30, 34, 40) drawn", dict(areaR=(100, 30, 34, 40))),
        ("odd Wa (33): the last line a nibble, the pixel past the area not written", dict(area=(40, 30, 33, 40))),
        ("y = dy = 32,767 with R 4,095: h 69,629 at the end, past the area (as a saturated 2-byte entry) — the whole area"
         " below, 0x10", dict(src=VNEW, y=32767, dy=32767, P=[4095], n=3)),
        ("y = dy = 32,767 with a ragged edge 0..40: h 65,534 .. 65,574 at the end, past the area (a 16-bit h would bring the"
         " front back into it)", dict(src=VNEW, y=32767, dy=32767, P=[0, 40], n=3)),
        ("a level backdrop (2): above the bands the backdrop", dict(back=2)),
    ]
    for what, over in cases:
        c = dict(AF2_P); c.update(over)
        pr, area, extra, mv, T = _af2_prog(c)
        fb, sh, r = _af_play(kf, pr, area, _af_every(T), extra, c.get("between"))
        if r != 0: check(f"BURN, {what}: the PLAY is taken", r, 0); continue
        sigma = c["h0"] ^ (0x1234 if c["opt"] & 0x80 else 0)
        check(f"BURN, {what}: steps 1..{T} equal the text's function (pixels differing a step); outside the area the shadow",
              (_burn_want(fb, sh, area, mv, c, sigma, T, c.get("back", NONE)), _af_ring()), ([0] * T, True))

    print("-- AF2: BURN folds (§12.6: h never falls, every painted pixel a function of j)")
    import random
    rnd = random.Random(16)
    c = dict(AF2_P, n=9, src=VNEW | 4 << 8)
    pr, area, extra, mv, T = _af2_prog(c)
    full, _, r = _af_play(kf, pr, area, _af_every(T), extra)
    ok = r == 0 and full[-1] != full[0]               # taken, and the area changed (a refused PLAY draws nothing, alike)
    for trial in range(5):
        sub = sorted(rnd.sample(_af_every(T), rnd.randint(1, T - 2)))
        if _af_every(T)[-1] not in sub: sub.append(_af_every(T)[-1])
        part, _, r = _af_play(kf, pr, area, sub, extra)
        ok &= r == 0 and part[-1] == full[-1] and all(part[i + 2] == full[1 + (tk - 1000) // 34] for i, tk in enumerate(sub))
    check("5 random schedules (steps passed over) of a 9-step BURN with the 0x10 ramp draw the every-step picture at each step"
          " they draw (each PLAY taken, the area changed)", ok, True)

    print("-- AF2: the ragged edge is in the read range (§12.3, §5.6)")
    setup = _af_arm(kf) + [m19(PROF4, prof(*AF2_P["P"])), m19(1200, prof(5))]
    def inst_after(h1, write):
        pr = prog2(track([_burn_of(AF2_P, 20, h1=h1)], NONE, (40, 30, 34, 40)), flags=OWN)
        lines = run(setup + [m19(16, pr), "tick 1000", play(0), "tick 1034", write, "inst 0"])
        return [int(l.split()[2]) for l in lines if l.startswith("inst ")][-1]
    check("a cache write over the ragged edge closes the instance (empty); a write just past a one-entry edge (its 4-B record's"
          " end) leaves it drawing", (inst_after(PROF4, m19(PROF4, prof(*AF2_P["P"]))), inst_after(1200, m19(1201, bytes(4)))), (0, 1))

def af2_refusal_checks(check, kf):
    print("-- AF2: BURN's refusals in §12.9's order (the walk's 5s, the none-backdrop rule's 2, the values' 12s), each case"
          " reaching its own check alone")
    A = (40, 30, 34, 24)
    setup = _af_arm(kf) + [m19(PROF4, prof(0, 3, 1)), m19(1050, prof(*range(129))), m19(TAB4, table(3000, 2000, 1000, 4096)),
                           m19(TAB4 + 8, table(100, 100, 300, 4096))]
    def plays(progs, P=(0, 0, 0, 0)):
        cmds = list(setup)
        for pr in progs: cmds += [close(0xFF), m19(16, pr), play(0, P=P), "dmg"]
        lines = run(cmds)
        d = [dmg([l]) for l in lines if l.startswith("dmg ")]
        r = rcs(lines)[-3 * len(progs) + 2::3]
        return [x["refReason"] if rc else 0 for rc, x in zip(r, d)]
    def B(n=4, back=NONE, area=A, flags=OWN, areaR=None, perlens=None, pre=0, post=0, **kw):
        segs = ([seg2(WAIT, pre)] if pre else []) + [_burn(n, **kw)] + ([seg2(WAIT, post)] if post else [])
        return prog2(track(segs, back, area, areaR=areaR, perlens=perlens), flags=flags)
    RV = seg2(REVEAL, 4, kind=3, src=5, dxL=10, dxR=10, dy=10)                 # a REVEAL of a level (§5.4), ease linear
    # first, and with nothing painted: the values' kw and fl, decided at a PLAY-AFTER behind a drawing out half (its own present
    # draws nothing of it) — with either check removed the taken program's first paint divides by 0, so the comparison here
    # fails before any paint of it ends the harness
    def after_r(pr):
        out = prog2(track([seg2(FILL, 3, kind=9)], 9, A), flags=OWN)
        lines = run(setup + [m19(16, out), m19(64, pr), "tick 1000", play(0, prog4=16), "tick 1010", play_after(1, 0, prog4=64), "dmg"])
        return dmg(lines)["refReason"] if rcs(lines)[-1] else 0
    check("BURN: kw 0 with Tmax 1 12, fl 0 12 — decided at a PLAY-AFTER behind a drawing out half, nothing of it painted; kw 0"
          " with Tmax 0 taken", [after_r(B(kwd=0, Tmax=1)), after_r(B(fl=0)), after_r(B(kwd=0, Tmax=0))], [12, 12, 0])
    cases = [
        ("BURN taken: the base program, over a level backdrop, between WAITs, opt bit 7, LAND, y = dy = 32,767",
         [B(), B(back=3), B(pre=2, post=1), B(opt=0x80), B(flags=OWN | LAND), B(y=32767, dy=32767)], [0] * 6),
        ("verb 9 (above 8) 5; BURN in a version-1 record 5",
         [prog2(track([seg2(9, 4)], NONE, A), flags=OWN), prog(track([seg(BURN, 4)], NONE, A))], [5, 5]),
        ("BURN kind 1, 2, 4 each 5", [B(kind=1), B(kind=2), B(kind=4)], [5, 5, 5]),
        ("each field BURN does not use (xL, dxL, lvl0, lvl1, anchor) 5; xR and dxR on a per-lens track 5",
         [B(xL=2, xR=2), B(dxL=1, dxR=1), B(lvl0=1), B(lvl1=1), B(anchor=1), B(areaR=A, xR=2), B(areaR=A, dxR=2)], [5] * 7),
        ("an opt bit other than 7 (bits 0, 6) 5; w1 bits 12-15 (each of 12 and 15) 5",
         [B(opt=1), B(opt=0x40), B(w1z=1), B(w1z=8)], [5, 5, 5, 5]),
        ("BURN without OWN 5", [B(flags=0)], [5]),
        ("a falling ease 5 — under a none backdrop and under a level one; a table with a hold, ease 0 and 1 taken",
         [B(ease=2, table=TAB4), B(back=3, ease=2, table=TAB4), B(ease=2, table=TAB4 + 8), B(ease=1)], [5, 5, 0, 0]),
        ("the ragged edge: n 129 5", [B(h1=1050)], [5]),
        ("the none-backdrop rule: two BURN segments in a track 2, a BURN and a REVEAL 2; two BURNs over a level backdrop taken",
         [prog2(track([_burn(3), seg2(WAIT, 1), _burn(3)], NONE, A), flags=OWN),
          prog2(track([_burn(3), RV], NONE, A), flags=OWN),
          prog2(track([_burn(3), _burn(3)], 3, A), flags=OWN)], [2, 2, 0]),
        ("the below source: 0x11 12, a level with a ramp byte 12, 0x10 with r past n 12, v 0x12 12; 0x10 with r = n taken",
         [B(src=VATT), B(src=5 | 1 << 8), B(src=VNEW | 5 << 8), B(src=0x12), B(src=VNEW | 4 << 8)], [12, 12, 12, 12, 0]),
        ("fl 0 12; kw 0 with Tmax 1 12; kw 0 with Tmax 0 taken", [B(fl=0), B(kwd=0, Tmax=1), B(kwd=0, Tmax=0)], [12, 12, 0]),
        ("an odd left edge 12 (both lenses, the right lens only on a per-lens track)",
         [B(area=(41, 30, 34, 24)), B(areaR=(43, 30, 34, 24))], [12, 12]),
        ("y < 0 12, dy < 0 12 (as s16): -1 and -32,768", [B(y=-1), B(dy=-1), B(y=-32768), B(dy=-32768)], [12, 12, 12, 12]),
        ("the order: kind 1 with fl 0 5 (the walk first); two BURNs in a none-backdrop track, one with fl 0, 2 (the rule before"
         " the values); a falling ease with fl 0 5",
         [B(kind=1, fl=0), prog2(track([_burn(3, fl=0), _burn(3)], NONE, A), flags=OWN), B(ease=2, table=TAB4, fl=0)], [5, 2, 5]),
    ]
    for what, progs, want in cases: check(f"BURN: {what}", plays(progs), want)
    lines = run(setup + [m19(16, B()), play(0), retarget(0), "dmg"])
    check("BURN: a RETARGET of a playing BURN instance 12 (an OWN program's shape)", (rcs(lines)[-1], dmg(lines)["refReason"]), (-1, 12))
    print("-- AF2: BURN only in an OWN program: a SET 5, a fire 5, a COMMIT 5 (§12.9)")
    barm = _af_arm(kf)[:3] + ["settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS | FLAG_BIND).hex(),
                              "msg " + kf, m19(PROF4, prof(0, 3, 1))]
    NOWN = B(flags=0)
    lines = run(barm + [m19(16, NOWN), M(bset(0, ANY, UP, 0, 1, 0)), "dmg"])
    set_r = (rcs(lines)[-1], dmg(lines)["refReason"])
    lines = run(barm + [m19(16, prog2(track([seg2(FILL, 2, kind=3)], 2, A))), M(bset(0, ANY, UP, 0, 1, 0)),
                        M(blst(0, count=8, shift=0, mark=1)), m19(16, NOWN), "tick 2000", "input 4 4 0"])
    fire_r = [l.split()[3] for l in asends(lines) if l.split()[3][8:12] == "9a07"]
    lines = run(barm + [M(blst(0, count=8, shift=0, mark=1)), m19(64, NOWN), M(commit_msg(0, 1, 0, 0, prog4=64)), "dmg"])
    commit_r = (rcs(lines)[-1], dmg(lines)["refReason"])
    check("BURN without OWN: a SET 5, a fire 5 (outcome 2), a COMMIT 5",
          (set_r, fire_r, commit_r), ((-1, 5), [applied(1, RING, UP, 2000, reason=5, outcome=2).split()[3]], (-1, 5)))
    # last, in a run of its own: with the edge's checks removed the PLAY is taken and its paint reads past the cache
    check("BURN: the ragged edge's record past the cache 5", plays([B(h1=0x3FFF)]), [5])

def af2_budget_checks(check, kf):
    print("-- AF2: BURN's step budget term (§12.9): 3·A + 10·Wa·min(S + Tmax, Ha) + 64·(NL + ⌈NL / kw⌉ + 1), kw read as 1"
          " when Tmax is 0")
    def one(pr):
        lines = run(_af_arm(kf) + [m19(PROF4, prof(0, 3, 1)), m19(16, pr), play(0), "dmg", "cost 0"])
        r = rcs(lines)[-1]
        return (dmg(lines)["refReason"] if r else 0), [int(l.split()[2]) for l in lines if l.startswith("cost ")][-1]
    def C(Wa, Ha, S, Tmax, kw, back=0):
        NL = (Wa + 1) >> 1
        k = 1 if Tmax == 0 else kw
        return 1024 + back + 3 * Wa * Ha + 10 * Wa * min(S + Tmax, Ha) + 64 * (NL + -(-NL // k) + 1)
    A, A3 = (40, 30, 34, 40), (40, 30, 33, 40)
    got = [one(prog2(track([_burn(4, S=4, Tmax=9, kwd=3)], NONE, A), flags=OWN)),
           one(prog2(track([_burn(4, S=30, Tmax=20, kwd=3)], NONE, A), flags=OWN)),
           one(prog2(track([_burn(4, S=4, Tmax=0, kwd=0)], NONE, A), flags=OWN)),
           one(prog2(track([_burn(4, S=4, Tmax=0, kwd=5)], NONE, A), flags=OWN)),
           one(prog2(track([_burn(4, S=2, Tmax=7, kwd=40)], NONE, A3), flags=OWN)),
           one(prog2(track([_burn(4, S=4, Tmax=9, kwd=3)], 3, A), flags=OWN))]
    check("kept C: S 4 Tmax 9 kw 3; the bands past Ha (S 30 + Tmax 20, min Ha 40); Tmax 0 with kw 0 and with kw 5 (both read"
          " as 1); kw 40 past NL over an odd Wa 33; a level backdrop (+ A)",
          got, [(0, C(34, 40, 4, 9, 3)), (0, C(34, 40, 30, 20, 3)), (0, C(34, 40, 4, 0, 0)), (0, C(34, 40, 4, 0, 5)),
                (0, C(33, 40, 2, 7, 40)), (0, C(34, 40, 4, 9, 3, back=34 * 40))])
    # one instance at the cap exactly and one unit over: the BURN track at the left (x < 64), six full FLOW new tracks (axis H,
    # 576 x 480) and one sized to the remainder beside it — eight tracks
    FLN = lambda ax: seg2(FLOW, 4, kind=SRC_NEW, lvl0=15, lvl1=15, h1=PROF4, w1=20, aux0=ax)
    def C_new(w, h, ax): return 1024 + 4 * w * h + 64 * ((w + 1) >> 1 if ax == 0 else h)
    FULL, rest = C_new(576, 480, 1), {}
    for h in range(1, 481):
        for w in range(1, 577):
            for ax in (0, 1): rest.setdefault(C_new(w, h, ax), (w, h, ax))
    def program(over):
        for h1 in range(480, 0, -1):
            for w1 in range(64, 5, -1):
                need = 8000000 + over - C(w1, h1, 8, 40, 8) - 6 * FULL
                if need in rest:
                    w, h, ax = rest[need]
                    return prog2(track([_burn(4, S=8, Tmax=40, kwd=8)], NONE, (0, 0, w1, h1)),
                                 *[track([FLN(1)], 3, (64, 0, 576, 480))] * 6, track([FLN(ax)], 3, (64, 0, w, h)), flags=OWN)
    ex, ov = one(program(0)), one(program(1))
    check("BURN beside seven FLOW new tracks: a sum of exactly 8,000,000 taken (its kept cost 8,000,000), one unit over 12",
          (ex, ov[0]), ((0, 8000000), 12))
    check("the largest accepted BURN: the whole panel with its bands the whole height (S + Tmax 480, kw 1) kept at 1,024 +"
          " 4,034,624 (§12.9: 4.04 M)", one(prog2(track([_burn(4, S=240, Tmax=240, kwd=1)], NONE, (0, 0, 640, 480)), flags=OWN)),
          (0, 1024 + 4034624))

def _fire_act(kf, Ha, late):
    """Fire (§12.12) at height Ha: the out half (OWN, BURN y 0, dy 24, ease-in, the level 0 below) PLAYed at 1000 in slot 0,
    the arriving frame in three batches under it, the in half (OWN + LAND, BURN y 24 — the carry —, dy Ha - 16, 0x10 with r 4)
    a PLAY-AFTER in slot 1, on time (before the out half's T) or late (after it), a frame under the in half after its step 5;
    returns the pixels differing at each read (the out half's 7 steps, the in half's 21) and the shadow equal at the end"""
    A = (0, 0, 640, Ha)
    R32 = [(i * 11) % 17 for i in range(32)]                                  # a ragged edge, n 32, 0..16 rows
    tab = [(4096 * j * j) // 49 for j in range(1, 8)]                       # ease-in over 7 steps
    po = dict(src=0, y=0, dy=24, P=R32, hot=15, tip=5, sc=3, em=11, dens=24, ch=0, Tmax=40, kw=8, S=8, fl=2, h0=0x5EED)
    pi = dict(po, src=VNEW | 4 << 8, y=24, dy=Ha - 24 + 8)
    OUT = prog2(track([_burn_of(po, 7, ease=2, table=TAB4)], NONE, A), flags=OWN)
    IN = prog2(track([_burn_of(pi, 21)], NONE, A), flags=OWN | LAND)
    third = Ha // 3
    frames = [_af_frame(((0, 0, 640, third), 9), ((30, 10, 200, 12), 15), ((400, 40, 90, 30), 2)),
              _af_frame(((0, third, 640, third), 12), ((50, third + 5, 300, 8), 1)),
              _af_frame(((0, 2 * third, 640, Ha - 2 * third), 4), ((100, Ha - 40, 400, 20), 14))]
    under = _af_frame(((200, Ha // 2, 100, 30), 7))
    rd, sd = "fpx %d %d %d %d" % A, "px %d %d %d %d" % A
    cmds = _af_arm(kf) + [m19(PROF4, prof(*R32)), m19(TAB4, table(*tab)), m19(16, OUT), m19(64, IN), rd, sd, "tick 1000",
                          play(0, tag=0x4242), rd, sd]
    for k in range(2, 8):
        if k in (3, 4, 5): cmds.append(frames[k - 3])
        if k == 6 and not late: cmds += ["tick 1150", play_after(1, 0, prog4=64, tag=0x4243)]
        cmds += [f"tick {1000 + 34 * (k - 1)}", "wake", rd, sd]
    t0 = 1300 if late else 1238
    if late: cmds += [f"tick {t0}", play_after(1, 0, prog4=64, tag=0x4243), rd, sd]
    else: cmds += [f"tick {t0}", "wake", rd, sd]
    for k in range(2, 22):
        if k == 6: cmds.append(under)
        cmds += [f"tick {t0 + 34 * (k - 1)}", "wake", rd, sd]
    lines = run(cmds)
    fb, sh = [l.split()[1] for l in lines if l.startswith("fpx ")], [l.split()[1] for l in lines if l.startswith("px ")]
    rows, got = _rows_of(fb[0], A), []
    for k in range(1, 8):
        got.append(_ndiff(burn_paint(rows, _rows_of(sh[k], A), A, k, tab[k - 1], po, po["h0"]), fb[k]))
    for k in range(1, 22):
        got.append(_ndiff(burn_paint(rows, _rows_of(sh[7 + k], A), A, k, _E(0, 21, k), pi, pi["h0"]), fb[7 + k]))
    return got, fb[-1] == sh[-1], len(fb)

def af2_acts_checks(check, kf):
    print("-- AF2: Fire's two halves (§12.12) at 352 and 480, every step, the frame in three batches, PLAY-AFTER on time and"
          " late, LAND")
    for Ha, late in ((352, False), (352, True), (480, False), (480, True)):
        got, landed, n = _fire_act(kf, Ha, late)
        check(f"Fire at {Ha}, the in half {'late (after the out half reached T)' if late else 'on time'}: the out half's 7 steps"
              " and the in half's 21 equal the text's function (the frame unseen under the out half, the new screen coming up"
              " below the scorch with its ramp, a frame under the in half at its next step); at T the area is the shadow (LAND)",
              (got, landed, n), ([0] * 28, True, 29))

# ---- ANIM AF2b (Damage FIRMWARE.md §14.2, §14.3, §14.8, §14.9): the decay backdrop 0x22 (bit 20) behind Phosphor trails —
# written from the contract text, never from the C. What a segment paints is read from its level-0 twin (the same program
# with backdrop 0 and reserved byte 0, which the text makes absolute); the decay is the text's D on everything else ----
DECAY = 0x22
def decay_D(f, s): return [max(0, (v * f) // 16 - s) for v in range(16)]          # §14.2: D(v) = max(0, ⌊v·f / 16⌋ − s)
DK_AREA = (41, 31, 36, 23)              # left edge odd (a low nibble first), right edge 77 odd (a high nibble alone last)
DK_AREA_R = (100, 31, 36, 23)           # the right lens's rect of a per-lens track (the same top and size, even edges)
DK_REC4, DK_REC4B = 1800, 1850          # off4 of two records (bytes 7,200 and 7,400)
DK_PIX = [((r * 7 + c * 3) % 15 + 1) if (r + 2 * c) % 5 else 0 for r in range(7) for c in range(10)]   # 10 x 7, zeros inside
DK_PIXB = [1 + (r + c) % 15 for r in range(4) for c in range(6)]                                       # 6 x 4, no zero
DK_RECS = [m19(DK_REC4, struct.pack("<HH", 10, 7) + rle1(DK_PIX)), m19(DK_REC4B, struct.pack("<HH", 6, 4) + rle1(DK_PIXB))]
DK_BIND = control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ENGINE | FLAG_EFFECTS | FLAG_BIND)
def _dk_draw(n, x=33, dx=36, y=29, dy=14, xR=None, dxR=None, opt=0x10, src=DK_REC4, **kw):
    """a DRAW strip pan of a record; opt bit 4: its 0s are not drawn, so its ground is left to the trail (§14.9)"""
    return seg2(DRAW, n, kind=0, src=src, xL=x, xR=x if xR is None else xR, y=y, dxL=dx, dxR=dx if dxR is None else dxR, dy=dy,
                lvl0=15, lvl1=15, opt=opt, **kw)
def _dk_prog(back, z, segs=None, area=DK_AREA, areaR=None, flags=0, before=(), after=(), version=2):
    tr = track(segs or [_dk_draw(8)], back, area, areaR=areaR, z=z)
    return prog2(*before, tr, *after, flags=flags) if version == 2 else prog(*before, tr, *after)
def _dk_play(kf, pr, events, area, lens="R", bound=()):
    """PLAY of `pr` at tick 1000 (its own present draws step 1), then each event in order: ("wake", tick) the engine's refresh
    (the preserve path) · ("msg" | "commit" | "discard", tick, cmd) a phone message through its own present (the direct path) ·
    ("lost", tick, cmd) a phone message whose present loses the claim (its display job held, the word taken while the job
    runs) · ("retarget", tick) · ("fire", tick) a bound fire (`bound`: the SET and the list; no PLAY then). This lens's area
    of the framebuffer and of the shadow after the PLAY (before the fire) and after each event; the PLAY's refusal reason (0:
    taken); whether the panel outside the area showed the shadow at every read"""
    l, t, w, h = area
    R = (max(0, l - 3), max(0, t - 3), min(640, l + w + 3) - max(0, l - 3), min(480, t + h + 3) - max(0, t - 3))
    rd = ["fpx %d %d %d %d" % area, "px %d %d %d %d" % area, "fpx %d %d %d %d" % R, "px %d %d %d %d" % R]
    arm = _af_arm(kf)
    if bound: arm[3] = "settings " + DK_BIND.hex()
    if lens != "R": arm[0] = "lens " + lens
    cmds = arm + DK_RECS + [m19(16, pr)] + list(bound) + ["tick 1000"]
    if not bound: cmds += [play(0), "dmg"]
    at = sum(1 for c in cmds if c.startswith("msg ")) - 1
    cmds += rd
    for e in events:
        cmds.append(f"tick {e[1]}")
        if e[0] == "wake": cmds.append("wake")
        elif e[0] in ("msg", "commit", "discard"): cmds.append(e[2])
        elif e[0] == "lost": cmds += ["hold 1", e[2], "eng claim", "hold 0", "eng letdown"]
        elif e[0] == "retarget": cmds.append(retarget(0))
        elif e[0] == "fire": cmds.append("input 4 4 0")
        cmds += rd
    lines = run(cmds)
    reason = 0 if bound else dmg([x for x in lines if x.startswith("dmg ")][:1])["refReason"] if rcs(lines)[at] else 0
    fpx, px = [x.split()[1] for x in lines if x.startswith("fpx ")], [x.split()[1] for x in lines if x.startswith("px ")]
    ring = all(fr[i] == pr_[i] for fr, pr_ in zip(fpx[1::2], px[1::2]) for i in range(len(fr))
               if not (l <= R[0] + i % R[2] < l + w and t <= R[1] + i // R[2] < t + h))
    return fpx[0::2], px[0::2], reason, ring
def _dk_want(fb, sh, tw, events, T, D, under=None):
    """§14.2-§14.3's area after the PLAY (or before the fire) and after each event. A step drawn on the engine's refresh at
    k < T shows each pixel its segment paints as over a level backdrop (the twin's read where not 0) and every other pixel
    D(what the framebuffer held there when the track painted: `under`'s level where an earlier track paints it each step, else
    the last picture); a step drawn on a phone message's present (the shadow copied first) and step T show the twin's read (a
    level-0 fill under the segment); a phone message's present that draws no step leaves the shadow's area. The steps as §5.3
    gives them: k = min(T, 1 + (now - t0) / 34); a refresh draws only k > d; a message's present draws k, or d again; a fire's
    instance is local and holds at T (§6.4)"""
    G = lambda s: [_HEXV[c] for c in s]
    fire = bool(events) and events[0][0] == "fire"
    pic, t0, d, done, local = G(fb[0] if fire else tw[0]), 1000, 0 if fire else 1, False, fire
    want = ["".join("%x" % v for v in pic)]
    for i, e in enumerate(events):
        tw_i, sh_i, k = G(tw[i + 1]), G(sh[i + 1]), min(T, 1 + (e[1] - t0) // 34)
        if e[0] == "fire": t0, d = e[1], 0
        elif e[0] == "retarget": t0, d, pic = e[1], 1, tw_i
        elif e[0] == "lost": pic = sh_i
        elif e[0] == "discard": pic, done = sh_i, True
        elif e[0] in ("msg", "commit"):
            local = local and e[0] != "commit"
            if done: pic = sh_i
            else: d = max(k, d); pic = tw_i; done = d == T and not local
        elif e[0] == "wake" and not done and k > d:
            base = [under.get(q, v) for q, v in enumerate(pic)] if under else pic
            pic = tw_i if k == T else [a if a else D[b] for a, b in zip(tw_i, base)]
            d = k; done = k == T and not local
        want.append("".join("%x" % v for v in pic))
    return want
def _dk_case(kf, z, events, T, lens="R", area=DK_AREA, bound=(), under=None, **kw):
    """the decay program (reserved byte z) and its level-0 twin on the same events: (both taken, pixels differing from the
    text's function at each read, the ring, the shadow equal to the twin's at every read), and the pixels the text says
    differ from the twin (the trail the case shows)"""
    fb, sh, r, ring = _dk_play(kf, _dk_prog(DECAY, z, **kw), events, area, lens, bound)
    tf, ts, r2, _ = _dk_play(kf, _dk_prog(0, 0, **kw), events, area, lens, bound)
    want = _dk_want(fb, sh, tf, events, T, decay_D(z >> 4, z & 15), under)
    trail = sum(a != b for x, y in zip(want, tf) for a, b in zip(x, y))
    return (r, r2, [sum(a != b for a, b in zip(x, y)) for x, y in zip(fb, want)], ring, sh == ts), trail

def af2b_decay_checks(check, kf):
    print("-- AF2b: the decay backdrop's paint (§14.2, §14.3) against the text's function at every read; outside the area the"
          " shadow; the shadow (END, a level-0 fill at T) as the level-0 twin's")
    every = [("wake", tk) for tk in _af_every(8)]
    sub = (50, 35, 13, 9)                                              # an earlier track's level-9 area inside DK_AREA
    under = {(y - DK_AREA[1]) * DK_AREA[2] + (x - DK_AREA[0]): 9
             for y in range(sub[1], sub[1] + sub[3]) for x in range(sub[0], sub[0] + sub[2])}
    inner = track([_dk_draw(8, x=50, dx=4, y=40, dy=2, opt=0, src=DK_REC4B)], NONE, (48, 38, 20, 12))
    w = lambda *ts: [("wake", x) for x in ts]
    cases = [
        ("(f, s) = (10, 1): a transparent strip pan over odd area edges, every step on the engine's refresh", 0xA1, every, {}),
        ("(15, 0)", 0xF0, every, {}),
        ("(1, 15): D is 0 everywhere, the pass a level-0 fill", 0x1F, every, {}),
        ("a per-lens track on the left lens (its own rect)", 0xA1, every, dict(areaR=DK_AREA_R, lens="L", xR=92)),
        ("a per-lens track on the right lens (its own rect, even edges)", 0xA1, every, dict(areaR=DK_AREA_R, area_r=1, xR=92)),
        ("a none-backdrop track inside it (0x22 paints its whole area)", 0xA1, every, dict(after=[inner])),
        ("an earlier track's level-9 area inside it: each refresh decays what that track drew at this present (D(9))", 0xA1,
         every, dict(before=[track([seg2(WAIT, 8)], 9, sub)], under=under)),
        ("a phone frame mid-notch (its step a level-0 fill; the next refresh's trail from it) and a step drawn again on the"
         " direct path", 0xA1, w(1034, 1068) + [("msg", 1102, AF_FRAME)] + w(1136, 1170) + [("msg", 1170, AF_FRAME2)]
         + w(1204, 1238), {}),
        ("a phone frame whose present lost the claim: no step; the next refresh decays the shadow's picture", 0xA1,
         w(1034, 1068) + [("lost", 1102, AF_FRAME)] + w(1136, 1170, 1204, 1238), {}),
        ("a RETARGET mid-motion: its step 1, drawn by its own present, has no trail", 0xA1,
         w(1034, 1068) + [("retarget", 1102)] + w(*[1102 + 34 * j for j in range(1, 8)]), {}),
    ]
    for what, z, events, kw in cases:
        kw = dict(kw); lens = kw.pop("lens", "R"); under_ = kw.pop("under", None); xR = kw.pop("xR", None)
        area = DK_AREA_R if (lens == "R" and kw.pop("area_r", 0)) else DK_AREA
        if xR is not None: kw["segs"] = [_dk_draw(8, xR=xR)]
        got, trail = _dk_case(kf, z, events, 8, lens=lens, area=area, under=under_, **kw)
        check(f"decay, {what}: both taken; each read equals the text's function; the ring the shadow; the shadow the twin's"
              f" (the text's trail: {trail} pixel(s) off the twin)", got, (0, 0, [0] * (len(events) + 1), True, True))
        if z != 0x1F: check(f"decay, {what}: the case shows a trail (pixels the text puts off the level-0 twin)", trail > 0, True)

    print("-- AF2b: a bound fire (§14.3: its first step, on the engine's refresh, decays the panel as the fire found it), its"
          " COMMIT mid-motion (the direct path: no trail) and a DISCARD (the shadow's area)")
    bound = [M(bset(0, ANY, UP, 0, 1, 0)), M(blst(0, count=8, shift=0, mark=1))]
    for what, events in (("COMMIT", [("fire", 2000)] + w(2000, 2034, 2068) + [("commit", 2068, M(commit_msg(0, 1, 0, 1)))]
                          + w(2102, 2136, 2170, 2204, 2238)),
                         ("DISCARD", [("fire", 2000)] + w(2000, 2034) + [("discard", 2068, M(discard_msg(0, 1, 0, 1)))]
                          + w(2102))):
        got, trail = _dk_case(kf, 0xA1, events, 8, bound=bound)
        check(f"decay, a bound fire and its {what}: each read equals the text's function; the ring the shadow; the shadow the"
              f" twin's", got, (0, 0, [0] * (len(events) + 1), True, True))
        check(f"decay, a bound fire and its {what}: the case shows a trail ({trail} pixel(s) off the twin)", trail > 0, True)

    print("-- AF2b: folds (§14.3: a step passed over is one dimming fewer; step T the same on every schedule)")
    import random
    rnd = random.Random(20)
    ok, full = True, None
    for trial in range(4):
        ticks = _af_every(8) if trial == 0 else sorted(rnd.sample(_af_every(8)[:-1], rnd.randint(1, 5))) + [_af_every(8)[-1]]
        got, trail = _dk_case(kf, 0xA1, [("wake", x) for x in ticks], 8)
        fb, _, r, _ = _dk_play(kf, _dk_prog(DECAY, 0xA1), [("wake", x) for x in ticks], DK_AREA)
        full = full or fb[-1]
        ok &= got == (0, 0, [0] * (len(ticks) + 1), True, True) and trail > 0 and fb[-1] == full and fb[1] != fb[0]
    check("4 schedules of the strip pan (every step, then steps passed over): each schedule's every read equals the text's"
          " function (each PLAY taken, a trail shown), and step T is the same picture on all", ok, True)

def af2b_refusal_checks(check, kf):
    print("-- AF2b: 0x22's refusals in §14.8's order (each 5 at the walk) and where it may stand (§14.2)")
    A = DK_AREA
    setup = _af_arm(kf) + DK_RECS
    def plays(progs, extra=()):
        cmds, at = list(setup), []
        for pr in progs:
            cmds += [close(0xFF), m19(16, pr), play(0)] + list(extra) + ["dmg"]
            at.append(sum(1 for c in cmds if c.startswith("msg ")) - 1 - len(extra))
        lines = run(cmds)
        r, d = rcs(lines), [dmg([x]) for x in lines if x.startswith("dmg ")]
        return [0 if r[i] == 0 else x["refReason"] for i, x in zip(at, d)]
    v1 = lambda z: prog(track([seg(DRAW, 8, kind=0, src=DK_REC4, xL=33, xR=33, y=29, dxL=36, dxR=36, dy=14, lvl0=15, lvl1=15,
                                   opt=0x10)], DECAY, A, z=z))
    inplace = lambda fl: prog2(track([seg2(SHRINK, 4)], DECAY, A, z=0xA1), flags=fl)
    inner = track([_dk_draw(8, x=50, dx=4, y=40, dy=2, opt=0, src=DK_REC4B)], NONE, (48, 38, 20, 12))
    check("5: 0x22 in a version-1 record (reserved byte 0xA1, and 0); in an OWN program; with f = 0 (reserved byte 0 — the"
          " committed input's form — and 0x0F); the reserved byte not 0 with a level and with none; on a track in place (SHRINK),"
          " in a plain program and in an OWN one",
          plays([v1(0xA1), v1(0), _dk_prog(DECAY, 0xA1, flags=OWN), _dk_prog(DECAY, 0), _dk_prog(DECAY, 0x0F),
                 _dk_prog(2, 0x01), _dk_prog(NONE, 0x10), inplace(0), inplace(OWN)]), [5] * 9)
    check("taken: 0x22 with (f, s) = (1, 0), (15, 15) and (10, 1); a none-backdrop track inside a 0x22 track (it paints its"
          " whole area); the same none track with no track around it: 2",
          plays([_dk_prog(DECAY, 0x10), _dk_prog(DECAY, 0xFF), _dk_prog(DECAY, 0xA1), _dk_prog(DECAY, 0xA1, after=[inner]),
                 prog2(inner)]), [0, 0, 0, 0, 2])
    lines = run(setup + [m19(16, _dk_prog(DECAY, 0xA1)), "tick 1000", play(0), "tick 1068", retarget(0), "dmg", "inst 0"])
    check("a RETARGET of a DRAW-only program with 0x22 is taken (§14.8), its instance drawing", (rcs(lines)[-1],
          [int(x.split()[2]) for x in lines if x.startswith("inst ")]), (0, [1]))
    barm = setup[:3] + ["settings " + DK_BIND.hex()] + setup[4:]
    lines = run(barm + [m19(16, _dk_prog(DECAY, 0xA1)), M(bset(0, ANY, UP, 0, 1, 0)), "dmg",
                        m19(16, _dk_prog(DECAY, 0)), M(bset(0, ANY, UP, 0, 1, 0)), "dmg"])
    d = [dmg([x]) for x in lines if x.startswith("dmg ")]
    check("a SET of a program with 0x22 is taken; with f = 0 it is refused 5", (rcs(lines)[-3], rcs(lines)[-1], d[-1]["refReason"]),
          (0, -1, 5))

def af2b_budget_checks(check, kf):
    print("-- AF2b: 0x22's budget term 3·A (§14.8) at the cap")
    full = (0, 0, 640, 480)
    def big(a7):
        # 6 × (1,024 + 3·307,200 + FILL's A) + (1,024 + a level's A + FILL's A) + (1,024 + a level's A7 + WAIT 0)
        return prog2(*[track([seg2(FILL, 2, kind=3)], DECAY, full, z=0xA1)] * 6, track([seg2(FILL, 2, kind=4)], 2, full),
                     track([seg2(WAIT, 2)], 3, a7))
    setup = _af_arm(kf) + DK_RECS
    out = []
    for a7 in ((0, 0, 64, 72), (0, 0, 11, 419)):
        lines = run(setup + [close(0xFF), m19(16, big(a7)), "tick 1000", play(0), "dmg"])
        out.append(0 if rcs(lines)[-1] == 0 else dmg(lines)["refReason"])
    check("six whole-panel 0x22 tracks with a FILL, a level track with a FILL and one of area 4,608: exactly 8,000,000, taken;"
          " the last area 4,609 (one unit over): 12", out, [0, 12])

def main():
    run_vectors.build()
    fails = 0
    def check(label, got, want):
        nonlocal fails
        ok = got == want
        print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"\n          got  {got}\n          want {want}"))
        fails += not ok
    # C3 F1: `--only NAME[,NAME…]` runs the named check groups alone (a pin watched to fail, one variant at a time)
    if "--only" in sys.argv:
        names = sys.argv[sys.argv.index("--only") + 1].split(",")
        kf = keyframe_hex()
        for n in names: globals()[n](check, kf)
        print("RESULT: " + ("all pass" if not fails else f"{fails} failure(s)"))
        return 1 if fails else 0

    print("-- §0 the capability field")
    caps = ldelim(110, b"\x0a\x03DMG" + field(2, CONTRACT) + field(3, FEATURES))
    out = sends(run(["lens R", "respond 08021005"]))
    check("a settings READ response ends with field 110 DamageCaps (contract 2, thirteen features: C1's bits 7 and 8, C2's 10,"
          " C3's 11, C4's 12 and 13)",
          len(out) == 1 and out[0].split()[3].endswith(caps.hex()), True)
    check("the left lens appends the field too, but its response does not leave the glasses",
          sends(run(["lens L", "respond 08021005"])), [])

    print("-- §3 telemetry, the status register, the flags")
    out = sends(run(["lens R", "tick 5000", "settings " + control(OP_TELEMETRY, 42).hex()]))
    check("TELEMETRY answers with the record (right lens, no lease)",
          out, [f"send 1 9 {telemetry(42, 5000, 0, 0, 0, 1).hex()}"])

    lines = run(["lens R", "tick 7000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(),
                 "settings " + control(OP_FLAGS_SET, 0x0100).hex(),
                 "tick 17000", "settings " + control(OP_TELEMETRY, 7).hex(),
                 "tick 200000", "settings " + control(OP_TELEMETRY, 8).hex(),
                 "settings " + control(OP_FLAGS_CLEAR, 0).hex()])
    out = sends(lines)
    check("FLAGS_SET PROBE is armed and echoed (90 s lease)",
          out[0], f"send 1 9 {telemetry(0, 7000, FLAG_PROBE, 0, 90000, 1).hex()}")
    check("FLAGS_SET of an unimplemented bit changes nothing, status 2",
          out[1], f"send 1 9 {telemetry(0, 7000, FLAG_PROBE, 2, 90000, 1).hex()}")
    check("flags hold while the lease holds; TELEMETRY reports the last recorded status",
          out[2], f"send 1 9 {telemetry(7, 17000, FLAG_PROBE, 2, 80000, 1).hex()}")
    check("a lapsed lease clears the flags, not the status register",
          out[3], f"send 1 9 {telemetry(8, 200000, 0, 2, 0, 1).hex()}")
    check("FLAGS_CLEAR records status 0", out[4], f"send 1 9 {telemetry(0, 200000, 0, 0, 0, 1).hex()}")

    lines = run(["lens L", "tick 7000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(),
                 "dmg", "settings " + control(OP_FLAGS_SET, 0x0100).hex(), "dmg", "tick 200000",
                 "settings " + control(OP_TELEMETRY, 8).hex(), "dmg"])
    check("the left lens answers nothing", sends(lines), [])
    d = [x for x in lines if x.startswith("dmg ")]
    check("the left lens still arms the flag it was written (read from its context)",
          (d[0].split()[1], d[0].split()[2]), (str(FLAG_PROBE), "0"))
    check("and records the refusal of an unimplemented bit", (d[1].split()[1], d[1].split()[2]), (str(FLAG_PROBE), "2"))
    check("and clears its flags at the lapse, keeping the register", (d[2].split()[1], d[2].split()[2]), ("0", "2"))

    out = sends(run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(),
                     "settings " + FC_RELEASE.hex(), "settings " + control(OP_TELEMETRY, 9).hex()]))
    check("FB_RELEASE clears the flags", out[-1], f"send 1 9 {telemetry(9, 1000, 0, 0, 0, 1).hex()}")

    short = bytes([0x08, 1, 0x10, 0]) + ldelim(112, b"DM\x01\x01\x2a")
    marker = bytes([0x08, 1, 0x10, 0]) + ldelim(112, b"XM\x01\x01\x2a\x00")
    out = sends(run(["lens R", "settings " + short.hex(), "settings " + marker.hex()]))
    check("a body of the wrong length or marker gets no answer", out, [])
    out = sends(run(["lens R", "settings " + marker.hex(), "settings " + control(OP_TELEMETRY, 11).hex()]))
    check("an unanswered malformed body is recorded: the next TELEMETRY reports status 1",
          out, [f"send 1 9 {telemetry(11, 0, 0, 1, 0, 1).hex()}"])
    out = sends(run(["lens R", "settings " + control(9, 0).hex()]))
    check("an unknown op is answered, status 1", out, [f"send 1 9 {telemetry(0, 0, 0, 1, 0, 1).hex()}"])

    print("-- F1.3 the panel-transfer stamp and the presented notify")
    kf = keyframe_hex()
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + kf, "dmg",
                 "settings " + control(OP_TELEMETRY, 1).hex()])
    d = dmg(lines)
    check("a presented keyframe is counted and its transfer stamped, with no notify while unarmed",
          (d["presents"], d["transferUs"], len(sends(lines))), (1, 1234, 1))
    check("TELEMETRY carries the stamp and the count (fields 15/16; the worker figure is the host's, see the docstring)",
          sends(lines)[-1], f"send 1 9 {telemetry(1, 1000, 0, 0, 90000, 1, worker=1234, transfer=1234, presents=1).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PRESENTED).hex(),
                 "msg " + kf, "msg " + kf])
    out = sends(lines)
    check("PRESENTED armed: a field-113 notify follows each transfer (the worker figure lags one frame)",
          out[1:], [f"send 1 9 {presented(1, 0, 1234).hex()}", f"send 1 9 {presented(2, 1234, 1234).hex()}"])
    lines = run(["lens L", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PRESENTED).hex(),
                 "msg " + kf, "dmg"])
    check("the left lens stamps its own transfer but sends nothing", (dmg(lines)["transferUs"], sends(lines)), (1234, []))

    print("-- F1.5 cache generation, CRC and cache-keep")
    data = bytes(range(256)) * 4
    write = bytes([12]) + (0).to_bytes(2, "little") + len(data).to_bytes(2, "little") + data
    cache_crc = zlib.crc32(data + bytes(CACHE_SIZE - len(data))) & 0xFFFFFFFF
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + write.hex(),
                 "settings " + control(OP_TELEMETRY, 3).hex(), "settings " + control(OP_CACHE_INFO, 4).hex()])
    out = sends(lines)
    check("a cache write bumps the generation; TELEMETRY reports size, not the CRC",
          out[0], f"send 1 9 {telemetry(3, 1000, 0, 0, 90000, 1, gen=1, cache=True).hex()}")
    check("CACHE_INFO adds the CRC-32 of the whole cache (zlib polynomial)",
          out[1], f"send 1 9 {telemetry(4, 1000, 0, 0, 90000, 1, gen=1, cache=True, crc=cache_crc).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + write.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_CACHE_KEEP).hex(),
                 "tick 200000", "settings " + control(OP_TELEMETRY, 5).hex(), "dmg",
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_INFO, 6).hex(), "dmg",
                 "tick 400000", "settings " + control(OP_TELEMETRY, 7).hex()])
    out = sends(lines); d = [x for x in lines if x.startswith("dmg ")]
    check("CACHE_KEEP armed: the lapse clears the flags and keeps the cache (the keep is latched)",
          (out[1], d[0].split()[4]), (f"send 1 9 {telemetry(5, 200000, 0, 0, 0, 1, gen=1, cache=True).hex()}", "1"))
    check("the fresh acquire after the lapse carries the cache over, same generation and CRC; the latch is spent",
          (out[2], d[1].split()[4]), (f"send 1 9 {telemetry(6, 200000, 0, 0, 90000, 1, gen=1, cache=True, crc=cache_crc).hex()}", "0"))
    check("not re-armed: the next lapse frees the cache (upstream's rule)",
          out[3], f"send 1 9 {telemetry(7, 400000, 0, 0, 0, 1, gen=1).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + write.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_CACHE_KEEP).hex(), "tick 200000",
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_INFO, 8).hex()])
    check("a lapse nobody noticed before the fresh acquire is settled the same way",
          sends(lines)[-1], f"send 1 9 {telemetry(8, 200000, 0, 0, 90000, 1, gen=1, cache=True, crc=cache_crc).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + write.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_CACHE_KEEP).hex(),
                 "settings " + FC_RELEASE.hex(), "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_TELEMETRY, 9).hex()])
    check("FB_RELEASE under CACHE_KEEP keeps the cache for the next acquire too",
          sends(lines)[-1], f"send 1 9 {telemetry(9, 1000, 0, 0, 90000, 1, gen=1, cache=True).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + write.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_CACHE_KEEP).hex(), "msg 0b",
                 "settings " + control(OP_TELEMETRY, 10).hex()])
    check("mode 11 (the hand-back to stock) frees the cache regardless",
          sends(lines)[-1], f"send 1 9 {telemetry(10, 1000, 0, 0, 0, 1, gen=1).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + write.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_CACHE_KEEP).hex(),
                 "tick 200000", "settings " + control(OP_TELEMETRY, 21).hex(),     # the lapse is noticed and settled
                 "settings " + FC_RELEASE.hex(),                                    # a release after it: settled once, the latch stands
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_INFO, 22).hex()])
    check("a release after a lapse already settled does not drop the latch: the cache still carries over",
          sends(lines)[-1], f"send 1 9 {telemetry(22, 200000, 0, 0, 90000, 1, gen=1, cache=True, crc=cache_crc).hex()}")

    print("-- the self-test (mode 16)")
    zero_crc = zlib.crc32(bytes(153600)) & 0xFFFFFFFF
    lines = run(["lens R", "tick 1000", "msg 1000", "settings " + FC_ACQUIRE.hex(), "msg 1000", "dmg",
                 "msg 1001" + "0c" + "0000" + "0100" + "aa", "dmg",          # a step carrying a mode-12 write: refused
                 "msg 1001" + kf, "dmg", "crc",
                 "msg 1002", "msg 1001" + kf, "dmg"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    crc_line = [l for l in lines if l.startswith("crc ")][0].split()
    check("begin needs the lease", rcs(lines)[:2], [-1, 0])
    check("a step with a non-drawing message (a cache write) is refused and counted",
          (rcs(lines)[2], d[1]["stSeq"], d[1]["stRefused"], d[1]["stCrc"], d[1]["cache"]), (-1, 1, 1, zero_crc, 0))
    check("a keyframe step lands in the scratch shadow: the live shadow is untouched and nothing is presented",
          (rcs(lines)[3], d[2]["stSeq"], d[2]["stRefused"], d[2]["stCrc"] != zero_crc, crc_line[1], crc_line[4], d[2]["presents"]),
          (0, 2, 0, True, f"{zero_crc:08x}", "0", 0))
    check("after end, a step is refused until the next begin", (rcs(lines)[4:], d[3]["stSeq"]), ([0, -1], 2))
    check("a refused step is also the last image-lane refusal: fields 23-25 name the step's mode and reason (mode 12 as a step: 8); after the end, the scratch (7)",
          ((d[0]["refMode"], d[0]["refReason"]), (d[1]["refMode"], d[1]["refReason"], d[1]["refSeq"]), (d[3]["refMode"], d[3]["refReason"])), ((16, 3), (12, 8, 0), (16, 7)))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg 1000", "msg 1001" + kf,
                 "settings " + control(OP_TELEMETRY, 12).hex(), "dmg", "tick 200000", "msg 1001" + kf, "dmg"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("TELEMETRY carries the step count, the refusal and the scratch CRC (fields 20-22)",
          sends(lines)[-1], f"send 1 9 {telemetry(12, 1000, 0, 0, 90000, 1, st=(1, 0, d[0]['stCrc'])).hex()}")
    check("the lease's lapse releases the scratch: the next step is refused and not counted", (rcs(lines)[-1], d[1]["stSeq"]), (-1, 1))

    print("-- the self-test: what a step may not reach (2026-09-14 review)")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + kf, "dmg", "crc", "msg 1000",
                 "msg 100103", "dmg",                                  # a mode-3 message of one byte
                 "msg 100106", "dmg",                                  # a mode-6 message of one byte
                 "msg 1001" + "08" + "01" + "0100" + "03", "dmg",      # a batch whose one sub-message is [03]
                 "crc"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    c0, c1 = [l.split() for l in lines if l.startswith("crc ")]
    check("a mode-3 or mode-6 message too short for its header, alone or inside a batch, is refused and counted, the scratch untouched",
          (rcs(lines)[-3:], [(x["stSeq"], x["stRefused"], x["stCrc"]) for x in d[1:]]),
          ([-1, -1, -1], [(1, 1, zero_crc), (2, 1, zero_crc), (3, 1, zero_crc)]))
    check("the live direct frame stays active and the stock BMP loader is never reached from a step (the normal path's fallback is closed there)",
          (d[0]["directActive"], [x["directActive"] for x in d[1:]], c0[8], c1[8], c1[1] == c0[1], c1[4]),
          (1, [1, 1, 1], "0", "0", True, "1"))

    print("-- F1.3: the mark across the display task's panel-off path (2026-09-14 review)")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PRESENTED).hex(),
                 "panel 0", "msg " + kf, "dmg",                        # the copy runs, the refresh does not
                 "panel 1", "refresh", "dmg", "refresh", "dmg"])       # the first refresh after transfers the preserved frame
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    first_dmg = next(i for i, l in enumerate(lines) if l.startswith("dmg "))
    check("a direct copy while the panel is off is counted, not stamped, not reported",
          (d[0]["presents"], d[0]["transferUs"], len(sends(lines[:first_dmg]))), (1, 0, 1))  # the one send so far: the FLAGS_SET reply
    check("the first refresh once the panel is back transfers the preserved frame: stamped and reported once, with the copy's sequence",
          (d[1]["transferUs"], sends(lines)[1:]), (1234, [f"send 1 9 {presented(1, 0, 1234).hex()}"]))
    check("a second stock refresh carries no mark: nothing more is stamped or sent", (d[2]["transferUs"], len(sends(lines))), (1234, 2))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PRESENTED).hex(),
                 "panel 0", "msg " + kf, "tick 200000", "panel 1", "refresh", "dmg"])
    check("after a lapse the stock copy clears the mark: the stock refresh that follows is neither stamped nor reported",
          (dmg(lines)["transferUs"], dmg(lines)["directActive"], len(sends(lines))), (0, 0, 1))

    print("-- the flags at every release point (2026-09-14, second review)")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(),
                 "tick 200000", "settings " + control(OP_TELEMETRY, 30).hex(),      # the lapse is noticed and settled: flags 0
                 "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(), "dmg",       # armed again, no lease held
                 "settings " + FC_RELEASE.hex(), "dmg",                              # FB_RELEASE after the settled lapse
                 "settings " + control(OP_TELEMETRY, 31).hex()])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("contract 2: a FLAGS_SET after a settled lapse (no lease) is refused with status 3 and arms nothing",
          (sends(lines)[1], d[0]["flags"], d[0]["status"]), (f"send 1 9 {telemetry(30, 200000, 0, 0, 0, 1).hex()}", 0, 3))
    check("FB_RELEASE after a settled lapse leaves the flags clear; the register keeps the refusal",
          (d[1]["flags"], sends(lines)[-1]), (0, f"send 1 9 {telemetry(31, 200000, 0, 3, 0, 1).hex()}"))
    lines = run(["lens R", "tick 5000", "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(), "dmg",
                 "settings " + FC_ACQUIRE.hex(), "dmg", "settings " + control(OP_TELEMETRY, 32).hex()])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("contract 2: a FLAGS_SET with no lease held is refused with status 3 and arms nothing (Adam's ruling, 2026-09-15)",
          (d[0]["flags"], d[0]["status"], sends(lines)[0], d[1]["flags"], sends(lines)[-1]),
          (0, 3, f"send 1 9 {telemetry(0, 5000, 0, 3, 0, 1).hex()}", 0, f"send 1 9 {telemetry(32, 5000, 0, 3, 90000, 1).hex()}"))
    lines = run(["lens R", "tick 5000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(),
                 "tick 200000", "settings " + control(OP_FLAGS_SET, FLAG_PROBE).hex(), "dmg"])
    check("a FLAGS_SET after an unnoticed lapse is refused the same way (the check settles the lapse first)",
          (dmg(lines)["flags"], dmg(lines)["status"]), (0, 3))

    print("-- §4 op 5 CACHE_SIZE, the v2 cache write, the refusal record, the partial path (Phase 2)")
    def v2write(off4, data): return (bytes([19]) + off4.to_bytes(2, "little") + len(data).to_bytes(2, "little") + data).hex()
    rec = bytes([8, 0, 4, 0]) + bytes([0xFF] * 2)                   # a 8x4 v2 record: 32 pixels of 15 as two 16-runs? no: [cnt|color]: 0xFF = 15 pixels of 15
    rec = bytes([8, 0, 4, 0]) + bytes([0xFF, 0xFF, 0x2F])            # 15 + 15 + 2 = 32 pixels of level 15
    lines = run(["lens R", "tick 1000", "settings " + control(OP_CACHE_SIZE, 128).hex(), "dmg",   # no lease: 3
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_SIZE, 0).hex(), "dmg",   # zero: 5
                 "settings " + control(OP_CACHE_SIZE, 161).hex(), "dmg",                           # C1: inside 64..256: 0
                 "settings " + control(OP_CACHE_SIZE, 257).hex(), "dmg",                           # over budget: 5
                 "settings " + control(OP_CACHE_SIZE, 128).hex(), "dmg",                           # ok
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + v2write(20000, rec), "dmg",                                              # 80,000: inside the 128 KiB
                 "settings " + control(OP_TELEMETRY, 40).hex(),
                 "settings " + control(OP_CACHE_SIZE, 64).hex(),                                   # allocated: 4
                 "settings " + control(OP_CACHE_INFO, 41).hex()])
    out = sends(lines); ds = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]; d = ds[-1]
    crc128 = zlib.crc32(bytes(80000) + rec + bytes(128 * 1024 - 80000 - len(rec))) & 0xFFFFFFFF
    check("CACHE_SIZE: status 3 with no lease, 5 for zero, 0 for 161 KiB (C1: the bound is 256), 5 for 257, 0 for 128 KiB",
          [x["status"] for x in ds[:5]], [3, 5, 0, 5, 0])
    check("the first v2 write allocates the 128 KiB and lands at 80,000: TELEMETRY reports the size in field 18",
          (rcs(lines), d["cacheBytes"], d["gen"], out[6]), ([0], 131072, 1, f"send 1 9 {telemetry(40, 1000, FLAG_DRAW2, 0, 90000, 1, gen=1, cache=True, size=131072).hex()}"))
    check("CACHE_SIZE once allocated: status 4, the size stands; CACHE_INFO's CRC covers the whole 128 KiB",
          out[8], f"send 1 9 {telemetry(41, 1000, FLAG_DRAW2, 4, 90000, 1, gen=1, cache=True, size=131072, crc=crc128).hex()}")
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + v2write(20000, rec), "dmg"])
    check("without op 5 the first write allocates the 64 KiB and a write at 80,000 is refused (reason 5)",
          (rcs(lines), dmg(lines)["cache"], dmg(lines)["refMode"], dmg(lines)["refReason"]), ([-1], 0, 19, 5))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg " + v2write(16, rec), "dmg",
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "msg " + v2write(16, rec), "dmg",
                 "msg " + kf, "msg 15" + "0000" + "0000" + "0800" + "0800" + "0f", "dmg",                 # a fill at (0,0 8x8) level 15
                 "msg 15" + "0000" + "0000" + "0800" + "0800" + "10", "dmg",                              # level 16: refused 12, seq 2
                 "settings " + control(OP_TELEMETRY, 42).hex(),
                 "msg 0700", "dmg"])                                                                     # mode 7 sub 0 clears the record
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("a v2 op with DRAW2 unarmed is refused with reason 9; armed, it runs",
          ((d[0]["refMode"], d[0]["refReason"]), rcs(lines)[:2], d[1]["gen"]), ((19, 9), [-1, 0], 1))
    check("a fill presents (a direct frame); a bad level is refused with reason 12 and the copy sequence at the time",
          (rcs(lines)[2:5], d[2]["presents"], (d[3]["refMode"], d[3]["refReason"], d[3]["refSeq"])), ([0, 0, -1], 2, (21, 12, 2)))
    check("TELEMETRY carries the refusal (fields 23-25) until mode 7 sub 0 clears it",
          (sends(lines)[-1], d[4]["refSeen"]),
          (f"send 1 9 {telemetry(42, 1000, FLAG_DRAW2, 0, 90000, 1, worker=0, transfer=1234, presents=2, gen=1, cache=True, ref=(21, 12, 2)).hex()}", 0))   # worker 0: the refused fill's own dispatch
    def batch(*subs): return (bytes([8, len(subs)]) + b"".join(len(s).to_bytes(2, "little") + s for s in subs)).hex()
    hint = lambda y0, y1: bytes([24]) + y0.to_bytes(2, "little") + y1.to_bytes(2, "little")
    fill = bytes([21]) + bytes([0, 0, 100, 0, 0x80, 2, 40, 0, 6])      # (0,100 640x40) level 6
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_PRESENTED).hex(),
                 "msg " + kf, "dmg",
                 "msg " + batch(hint(100, 139), fill), "dmg",              # rows 100..139 through the partial entry
                 "msg " + batch(fill), "dmg",                              # no hint: the full refresh
                 "ops a6ng", "msg " + batch(hint(100, 139), fill), "dmg",  # an A6N-G pair: the full refresh, the entry never called
                 "ops none", "msg " + batch(hint(100, 139), fill), "dmg",
                 "settings " + control(OP_TELEMETRY, 43).hex()])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    p = [x for x in sends(lines) if "8a07" in x]
    check("mode 24 in a batch on a JBD4010 record: the present goes through the partial entry (40 rows: 4,300 µs), path 1; without a hint the full refresh, path 0",
          ([(x["lastPath"], x["partials"], x["transferUs"]) for x in d[1:3]], rcs(lines)),
          ([(1, 1, 4300), (0, 1, 1234)], [0, 0, 0, 0, 0]))
    check("on an A6N-G record, or none, the hint is accepted and the full refresh runs (the record's partial entry is never called)",
          [(x["lastPath"], x["partials"], x["transferUs"]) for x in d[3:5]], [(0, 1, 1234), (0, 1, 1234)])
    check("the presented notify carries the path as field 6; TELEMETRY the last one as field 26",
          (p[1], p[2], sends(lines)[-1].endswith((field(26, 0) + b"".join(field(30 + i, 0) for i in range(4))
                                                  + b"".join(field(f, 0) for f in (35, 36, 38, 39, 40, 42, 43))).hex())),   # C3: 40; C4 F3: 42, 43
          (f"send 1 9 {presented(2, 1234, 4300, path=1).hex()}", f"send 1 9 {presented(3, 4300, 1234).hex()}", True))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "msg " + (bytes([23, 0, 0]) + bytes([0, 0, 100, 0, 0x80, 2, 40, 0])).hex(), "dmg",   # capture slot 0
                 "tick 200000", "settings " + control(OP_TELEMETRY, 44).hex(), "dmg",                              # the lapse frees it
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + (bytes([23, 1, 0])).hex(), "dmg"])                                                        # restore: empty (7)
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("a save-under slot holds its rect's bytes and is freed at the lease's lapse; a restore after it is refused (7)",
          (d[0]["slotBytes"], d[1]["slotBytes"], rcs(lines)[-1], (d[2]["refMode"], d[2]["refReason"])), (12800, 0, -1, (23, 7)))

    print("-- the Phase 2 review (2026-09-15)")
    def partial(lines):
        l = [x for x in lines if x.startswith("partial ")][-1].split()
        return [int(v) for v in l[1:]]
    fill_at = lambda y: bytes([21]) + bytes([0, 0, y, 0, 0x80, 2, 10, 0, 6])    # (0,y 640x10) level 6
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf,
                 "panel 0", "msg " + batch(hint(0, 9), fill_at(0)), "msg " + batch(hint(100, 109), fill_at(100)), "dmg",
                 "panel 1", "msg " + batch(hint(200, 209), fill_at(200)), "dmg", "partial"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("a hinted frame after frames whose refresh the panel-off path skipped is sent whole: rows 0..9 and 100..109 were never transferred",
          (d[0]["partials"], d[1]["partials"], d[1]["lastPath"]), (0, 0, 0))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "panel 0", "msg " + batch(hint(300, 309), fill_at(44)), "panel 1", "refresh", "dmg", "partial"])
    check("the first refresh after the panel is back sends the preserved frame whole, not the skipped frame's hinted rows",
          (dmg(lines)["partials"], dmg(lines)["lastPath"], dmg(lines)["transferUs"]), (0, 0, 1234))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "msg " + batch(hint(100, 109), fill_at(100)), "partial",
                 "msg 0702", "msg " + batch(hint(100, 109), fill_at(100)), "partial", "dmg"])
    p = [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("partial ")]
    check("the partial entry is called with a Damage job's own arguments (0, 0, 0, y0, 640, y1)", p[0], [1, 0, 0, 0, 100, 640, 109])
    check("while the diagnostic overlay is drawn into the framebuffer the refresh is full", (p[1][0], dmg(lines)["lastPath"]), (1, 0))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "hold 1", "msg " + batch(hint(100, 109), fill_at(100)), "refresh", "partial", "hold 0", "dmg"])
    check("a stock job whose copy takes the pending Damage frame still sends whole 640-column rows (its own arguments are 576x288)",
          partial(lines), [1, 0, 0, 0, 100, 640, 109])
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "msg 0702", "msg " + batch(hint(100, 109), fill_at(100)), "msg 0701",
                 "msg " + batch(hint(100, 109), fill_at(100)), "partial", "msg " + batch(hint(100, 109), fill_at(100)), "partial"])
    p = [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("partial ")]
    check("the first refresh after the overlay is hidden is full (its rows still show it); the one after is partial again",
          (p[0][0], p[1][0]), (0, 1))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_CACHE_SIZE, 63).hex(), "dmg", "settings " + control(OP_CACHE_SIZE, 64).hex(), "dmg",
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "msg " + v2write(16000, rec), "dmg"])
    ds = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("CACHE_SIZE below 64 KiB is refused (status 5): modes 12/13/14 bound their records by the first 64 KiB of any cache",
          (ds[0]["status"], ds[1]["status"], ds[2]["cacheBytes"]), (5, 0, 65536))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_CACHE_KEEP).hex(),
                 "settings " + control(OP_CACHE_SIZE, 128).hex(), "settings " + FC_RELEASE.hex(), "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "msg " + v2write(4, rec), "dmg"])
    check("the size asked for goes at a release point even when CACHE_KEEP is latched and no cache was up",
          dmg(lines)["cacheBytes"], 65536)
    lines = run(["lens R", "tick 1000", "msg " + v2write(0xFFFF, rec), "dmg",
                 "settings " + FC_ACQUIRE.hex(), "msg " + v2write(0xFFFF, rec), "dmg", "msg 13", "dmg"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("mode 19 checks the lease (3) and DRAW2 (9) before an entry past the cache (5); an empty list needs them too",
          [(x["refMode"], x["refReason"]) for x in d], [(19, 3), (19, 9), (19, 9)])
    for lens in ("L", "R"):
        lines = run([f"lens {lens}", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                     "msg " + kf,
                     "msg " + (bytes([0x95]) + bytes([0, 0, 0, 0, 10, 0, 10, 0]) + bytes([0x7b, 2, 0, 0, 10, 0, 10, 0]) + bytes([7])).hex(), "dmg",
                     "msg " + (bytes([0x95]) + bytes([0, 0, 0, 0, 10, 0, 10, 0]) + bytes([0, 0, 0, 0, 20, 0, 10, 0]) + bytes([7])).hex(), "dmg"])
        d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
        check(f"lens {lens}: a per-lens pair is checked whole on both lenses — the right rect past the panel, or two sizes, is refused (2) on this lens too",
              (rcs(lines)[1:], (d[0]["refMode"], d[0]["refReason"]), (d[1]["refMode"], d[1]["refReason"])), ([-1, -1], (0x95, 2), (0x95, 2)))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "msg 10", "dmg"])
    check("a mode-16 message with no sub-op records its refusal (1)", (dmg(lines)["refMode"], dmg(lines)["refReason"]), (16, 1))

    print("-- the second Phase 2 review (2026-09-15): the panel behind a partial refresh")
    def panel_crc(lines):
        l = [x for x in lines if x.startswith("crc ")][-1].split()
        return {"shadow": l[1], "fb": l[2], "panel": l[10]}
    bad_draw = bytes([17]) + (0xFFFF).to_bytes(2, "little") + bytes([0, 0, 0, 0, 0x0F])   # a record past any cache: refused 5
    # A batch that is refused part-way has already changed the shadow and presents nothing. The
    # rows it changed are not on the panel, so the next hinted present must send the whole frame
    # (FIRMWARE.md §4, mode 24) — otherwise those rows stay stale until some later full refresh.
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "crc",
                 "msg " + batch(fill_at(0), bad_draw), "dmg", "crc",
                 "msg " + batch(hint(200, 209), fill_at(200)), "dmg", "crc", "partial"])
    d = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    c = [panel_crc(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("crc ")]
    check("a batch refused part-way changes the shadow and presents nothing: the hinted frame after it is sent whole",
          (rcs(lines), d[1]["lastPath"], d[1]["partials"], c[2]["panel"] == c[2]["fb"]), ([0, -1, 0], 0, 0, True))
    # The same rule for stock content: after the lease lapses the stock compositor repaints, so
    # the panel is no longer the previous Damage frame.
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "msg " + batch(hint(100, 109), fill_at(100)), "partial",
                 "tick 200000", "refresh",
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + batch(hint(220, 229), fill_at(220)), "dmg", "crc", "partial"])
    pcalls = [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("partial ")]
    check("a stock repaint puts stock content on the panel: the first hinted frame after it is sent whole",
          (pcalls[0][0], pcalls[1][0], dmg(lines)["lastPath"], panel_crc(lines)["panel"] == panel_crc(lines)["fb"]),
          (1, 1, 0, True))
    # And after an explicit release, whose fresh acquire follows.
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "settings " + FC_RELEASE.hex(), "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + batch(hint(100, 109), fill_at(100)), "dmg", "partial"])
    check("the first hinted frame of a session that follows a release is sent whole",
          (partial(lines)[0], dmg(lines)["lastPath"]), (0, 0))
    # The gate came free with the previous frame still pending: the message is dropped whole and
    # recorded (reason 14), and nothing of it reaches the shadow.
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "crc", "hold 1", "msg " + batch(hint(100, 109), fill_at(100)),
                 "msg " + batch(fill_at(220)), "dmg", "crc", "hold 0"])
    c = [panel_crc(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("crc ")]
    check("a gated message that finds the previous frame still pending is dropped whole and recorded (14)",
          (rcs(lines)[-1], (dmg(lines)["refMode"], dmg(lines)["refReason"]), c[0]["shadow"] != c[1]["shadow"]),
          (-1, (8, 14), True))
    # One job's hint belongs to that job's refresh: the worker queues the next frame in the window
    # between a copy and its refresh, and the hint the copy latched is the one that runs.
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "split 1",
                 "msg " + batch(hint(100, 109), fill_at(100)),      # copied; its refresh waits
                 "msg " + batch(hint(220, 229), fill_at(220)),      # queued in that window
                 "split 0", "partial", "dmg", "crc"])
    pcalls = [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("partial ")]
    check("the hint a copy latched runs with that copy's refresh, not with a later frame's",
          (pcalls[-1][0], panel_crc(lines)["panel"] == panel_crc(lines)["fb"]), (2, True))
    # The panel model itself: a partial refresh transfers its rows and nothing else, so a hint
    # that misses a row the same batch changed leaves that row stale — this is what the phone's
    # own model has to reproduce, and why a short hint fails the oracle before it reaches glass.
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, "crc", "msg " + batch(hint(100, 109), fill_at(100), fill_at(240)), "crc", "dmg",
                 "msg " + batch(fill_at(120)), "crc"])
    c = [panel_crc(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("crc ")]
    check("a hint that misses a row the batch changed leaves it off the panel; the next full refresh brings the panel back to the framebuffer",
          (dmg(lines)["lastPath"], c[1]["panel"] == c[1]["fb"], c[2]["panel"] == c[2]["fb"]), (1, False, True))

    # ---- 2026-09-16 review -------------------------------------------------------------
    # A copy that FAILS (no framebuffer) hands the panel to stock, so the F1.3 mark must go with
    # it. Left standing, the refresh that follows STAMPED that stock transfer as a Damage frame's
    # and sent a presented notify for a frame that never went — the record Phase 2's test stop
    # prices with. The mark itself reads 0 either way by the time the message returns (the
    # refresh hook consumes it), so the notify count is what this asks about.
    notifies = lambda lines: len([l for l in sends(lines) if "8a07" in l.split()[3]])
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_PRESENTED | FLAG_DRAW2).hex(),
                 "msg " + kf,                                                  # presented: one notify
                 "panel 0", "msg " + batch(fill_at(100)),                      # copied, refresh skipped: none
                 "panel 1", "fb 0", "msg " + batch(fill_at(140)), "dmg",       # the copy fails: none
                 "fb 1"])
    check("a copy with no framebuffer gives the panel back to stock: no presented notify, and the"
          " next frame is not priced from it", (notifies(lines), dmg(lines)["lastPath"]), (1, 0))

    # ---- C1 (FIRMWARE.md §5.8, §5.9, §5.11 row 3; C1-decisions A.1, A.7, A.18, A.19) --------------------
    print("-- C1: the flags, op 5 at 256, fields 27-29, the sticky reply bit")
    tel = lambda *a, **k: f"send 1 9 {telemetry(*a, **k).hex()}"
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_ENGINE).hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_ZWRITE).hex(),
                 "settings " + control(OP_FLAGS_SET, 0x0100).hex(),
                 "settings " + FC_RELEASE.hex(), "settings " + control(OP_TELEMETRY, 6).hex()])
    # C2: bit 4 is BIND now (FIRMWARE.md §6.8), so the unimplemented bit this check named was bit 6; C3: bit 6 is EFFECTS
    # (FIRMWARE.md §7.9), so it is bit 7 now (the build spec's F1: the sanctioned change); C4 F3: bit 7 is PULSE (§8.7), so
    # it is bit 8 now
    check("FLAGS_SET ENGINE (bit 3) and ZWRITE (bit 5) arm with status 0; bit 8 is not implemented (status 2, the set"
          " stands); a release point clears them", sends(lines),
          [tel(0, 1000, FLAG_ENGINE, 0, 90000, 1), tel(0, 1000, FLAG_ZWRITE, 0, 90000, 1),
           tel(0, 1000, FLAG_ZWRITE, 2, 90000, 1), tel(6, 1000, 0, 2, 0, 1)])
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_CACHE_SIZE, 256).hex(), "dmg",
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "msg " + v2write(60000, rec), "dmg"])
    ds = [dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg ")]
    check("op 5 at 256 KiB: status 0; the first write allocates 262,144 B and lands at 240,000 (past 160 KiB)",
          (ds[0]["status"], rcs(lines), ds[1]["cacheBytes"], ds[1]["gen"]), (0, [0], 262144, 1))
    lines = run(["lens R", "tick 1000", "arena", "settings " + control(OP_TELEMETRY, 5).hex()])
    check("fields 27-29 are each arena's largest free block in KiB from the walk that gives 7-9 (arenas 20 and 27"
          " planted: 434 of 438 free, 163 of 167; arena 13 does not validate here, so 7 and 27 are omitted)",
          sends(lines), [tel(5, 1000, 0, 0, 0, 1, free={20: 438, 27: 167}, big={20: 434, 27: 163})])
    lines = run(["lens R", "tick 1000", "toolong", "settings " + control(OP_TELEMETRY, 2).hex(),
                 "settings " + control(OP_TELEMETRY, 3).hex(), "msg 0700", "settings " + control(OP_TELEMETRY, 4).hex()])
    check("a package too long for its buffer is not sent and sets field 11 bit 5, sticky until mode 7 sub 0 (A.19)",
          sends(lines), [tel(2, 1000, 0, 0, 0, 1, diag=32), tel(3, 1000, 0, 0, 0, 1, diag=32), tel(4, 1000, 0, 0, 0, 1)])

    print("-- C1: mode 25, the deflated cache write (FIRMWARE.md §5.9)")
    def entries(*es): return b"".join(o.to_bytes(2, "little") + len(d).to_bytes(2, "little") + d for o, d in es)
    def zw(lst, level=6): return (bytes([25]) + zlib.compress(lst, level)).hex()
    def refs(lines): return [(x["refMode"], x["refReason"]) for x in (dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg "))]
    def gens(lines): return [x["gen"] for x in (dmg(lines[:i + 1]) for i, l in enumerate(lines) if l.startswith("dmg "))]
    lst = entries((4, bytes(range(100))), (200, bytes(range(37, 74))))
    image = bytearray(CACHE_SIZE); image[16:116] = bytes(range(100)); image[800:837] = bytes(range(37, 74))
    want = tel(7, 1000, FLAG_DRAW2 | FLAG_ZWRITE, 0, 90000, 1, gen=1, cache=True, crc=zlib.crc32(bytes(image)) & 0xFFFFFFFF)
    arm = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex()]
    a = run(arm + ["msg " + (bytes([19]) + lst).hex(), "settings " + control(OP_CACHE_INFO, 7).hex()])
    b = run(arm + ["msg " + zw(lst), "settings " + control(OP_CACHE_INFO, 7).hex()])
    check("mode 25 equals mode 19 on the same list: the same CACHE_INFO record — one bump, the cache's CRC over both entries",
          (rcs(a), sends(a)[-1], rcs(b), sends(b)[-1]), ([0], want, [0], want))
    lines = run(arm + ["msg " + zw(b""), "msg " + zw(entries((4, b""), (9, b""))), "dmg"])
    check("mode 25 of an empty list, or of entries carrying no data: accepted, nothing written, no bump, no cache",
          (rcs(lines), dmg(lines)["gen"], dmg(lines)["cache"]), ([0, 0], 0, 0))
    ok16, over = entries((0, bytes([7]) * 16380)), entries((0, bytes([7]) * 16381))
    lines = run(arm + ["msg " + zw(ok16), "dmg", "msg " + zw(ok16, 0), "dmg", "msg " + zw(over), "dmg", "msg " + zw(over, 0), "dmg"])
    check("an inflate of exactly 16,384 B is written (deflated and stored streams, one bump each); 16,385 B is refused (13)"
          " and writes nothing", (len(ok16), len(over), rcs(lines), gens(lines), refs(lines)[2:]),
          (16384, 16385, [0, 0, -1, -1], [1, 2, 2, 2], [(25, 13), (25, 13)]))
    z = zlib.compress(lst)
    lines = run(arm + ["msg " + (bytes([25]) + z[:-6]).hex(), "dmg", "msg " + (bytes([25]) + z[:2] + bytes([0xFF]) + z[3:]).hex(), "dmg"])
    check("a broken stream (cut short; a block of the reserved type) is refused (13) and writes nothing",
          (rcs(lines), gens(lines), refs(lines)), ([-1, -1], [0, 0], [(25, 13), (25, 13)]))
    lines = run(["lens R", "tick 1000", "msg " + zw(lst), "dmg",
                 "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_ZWRITE).hex(), "msg " + zw(lst), "dmg",
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), "msg " + zw(lst), "dmg",
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex(), "msg 1978", "dmg",
                 "msg " + zw(entries((0x4000, bytes(8)))), "dmg",
                 "msg " + zw(lst[:3]), "dmg",
                 "msg " + batch(bytes([25]) + z), "dmg"])
    check("mode 25's order: no lease (3), DRAW2 off (9), ZWRITE off (15), two bytes (1); then mode 19's own checks on the"
          " list: an entry past the 64 KiB cache (5), an entry header cut short (1); in a batch the batch refuses it (8,"
          " its own mode byte, as for 19)",
          (rcs(lines), refs(lines), gens(lines)[-1]),
          ([-1] * 7, [(25, 3), (25, 9), (25, 15), (25, 1), (25, 5), (25, 1), (8, 8)], 0))
    lines = run(arm + ["msg 1000", "msg " + (bytes([16, 1]) + bytes([25]) + z).hex(), "dmg",
                       "msg " + (bytes([16, 1]) + bytes([26, 2, 0])).hex(), "dmg"])
    check("a self-test step may carry neither mode 25 nor mode 26 (8)", (rcs(lines), refs(lines)), ([0, -1, -1], [(25, 8), (26, 8)]))

    print("-- C1: the engine's busy word and its release points (FIRMWARE.md §5.11 row 3)")
    def engs(lines): return [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("eng ") and not l.startswith("eng claim")]
    def claimed(lines): return [int(l.split()[2]) for l in lines if l.startswith("eng claim ")]
    def frees(lines): return [int(l.split()[1]) for l in lines if l.startswith("heap ")]
    w19 = "msg " + v2write(16, rec)
    base = ["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(), w19]
    lines = run(base + ["eng plant", "heap", "eng claim", "settings " + FC_RELEASE.hex(), "eng", "heap",
                        "eng claim", "eng", "eng letdown", "eng", "heap"])
    e, h, c = engs(lines), frees(lines), claimed(lines)
    check("a release point that finds the word held marks it PENDING with the cache owed, and ends and frees nothing under it",
          (c[0], e[0], h[1] - h[0]), (1, [2, 1, 1, 4], 0))
    check("a claim while PENDING fails and leaves the word PENDING (a compare-exchange from IDLE, never an exchange)",
          (c[1], e[1]), (0, [2, 1, 1, 4]))
    check("the holder's let-down settles: every instance ends, the cache is taken and freed once, the word goes IDLE",
          (e[2], h[2] - h[0]), ([0, 0, 0, 0], 1))
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(),
                 "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_CACHE_KEEP).hex(), w19,
                 "eng plant", "heap", "eng claim", "settings " + FC_RELEASE.hex(), "eng", "eng letdown", "eng", "heap"])
    e, h = engs(lines), frees(lines)
    check("with CACHE_KEEP latched the held release point owes no cache: the settlement ends the instances, keeps the cache",
          (e[0], e[1], h[1] - h[0]), ([2, 0, 1, 4], [0, 0, 1, 0], 0))
    lines = run(base + ["eng plant", "heap", "tick 200000", "settings " + control(OP_TELEMETRY, 1).hex(), "eng", "heap",
                        "settings " + FC_RELEASE.hex(), "settings " + FC_ACQUIRE.hex(), "msg 0b", "eng", "heap"])
    e, h = engs(lines), frees(lines)
    check("with the word IDLE a release point (a lapse noticed) ends every instance and frees the cache at once; three more"
          " (FB_RELEASE, a fresh acquire, mode 11) free nothing more", (e[0], h[1] - h[0], e[1], h[2] - h[0]),
          ([0, 0, 0, 0], 1, [0, 0, 0, 0], 1))
    lines = run(base + ["eng claim", "msg " + v2write(64, rec), "dmg",
                        "msg " + (bytes([12]) + (512).to_bytes(2, "little") + (4).to_bytes(2, "little") + bytes(4)).hex(), "dmg",
                        "settings " + control(OP_FLAGS_SET, FLAG_DRAW2 | FLAG_ZWRITE).hex(), "msg " + zw(lst), "dmg",
                        "eng letdown", "msg " + v2write(64, rec), "dmg", "eng"])
    check("a cache write (19, 12, 25) that cannot claim the word is refused whole (14) and writes nothing; after the"
          " let-down it lands", (rcs(lines), refs(lines)[:3], gens(lines), engs(lines)[-1][0]),
          ([0, -1, -1, -1, 0], [(19, 14), (12, 14), (25, 14)], [1, 1, 1, 2], 0))

    print("-- C1: the context-survival check (FIRMWARE.md §5.9, A.18)")
    def alive(lines): return [int(v) for v in [l for l in lines if l.startswith("alive ")][-1].split()[1:]]
    lines = run(["lens R", "tick 1000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "msg " + kf, w19, "tick 500", "alive 1000", "settings " + control(OP_TELEMETRY, 9).hex()])
    check("a context whose record is ahead of the tick (a boot since restarted) is refused by peek and its twin; get makes"
          " a new one, with this boot's record, and writes nothing into the old block", alive(lines), [0, 0, 0, 1, 500])
    check("and the new context starts clean: no lease, no flags, no presents, no cache generation, no cache",
          sends(lines)[-1], tel(9, 500, 0, 0, 0, 1))
    lines = run(["lens R", "tick 5000", "alive 1000", "tick 7000", "alive 7000"])
    check("a record behind the tick, or at it, is a live context: kept, and get writes this boot's record",
          [[int(v) for v in l.split()[1:]] for l in lines if l.startswith("alive ")], [[1, 1, 1, 0, 5000], [1, 1, 1, 1, 7000]])

    lines = run(["lens R", "tick 3000000000", "settings " + FC_ACQUIRE.hex(), "settings " + control(OP_FLAGS_SET, FLAG_DRAW2).hex(),
                 "tick 3000000100", "dmg", "alive 3000000100"])
    check("a context made at an uptime past 2^31 ticks is live from its creation: the lease and the flags taken on it hold"
          " (with a record of 0 it read as ahead at the next peek and every get made another)",
          (dmg(lines)["flags"], alive(lines)[:3]), (FLAG_DRAW2, [1, 1, 1]))

    motion_checks(check, kf)
    engine_checks(check, kf)
    fx1_checks(check, kf)
    fx3_checks(check, kf)
    inst_checks(check, kf)
    bind_checks(check, kf)
    fire_checks(check, kf)
    hold_checks(check, kf)
    answer_checks(check, kf)
    bind_release_checks(check, kf)
    vscale_checks(check, kf)
    ownfree_checks(check, kf)
    effects_flag_checks(check, kf)
    pulse_checks(check, kf)                 # C4 F3
    v2_walk_checks(check, kf)
    own_checks(check, kf)
    new_checks(check, kf)
    owned_fire_checks(check, kf)
    clip_checks(check, kf)
    destroy_checks(check, kf)
    fast_checks(check, kf)
    f3_checks(check, kf)
    f3_refusal_checks(check, kf)
    f3_wide_checks(check, kf)
    f4_checks(check, kf)
    f4_wide_checks(check, kf)
    f5_draw_checks(check, kf)
    f5_after_checks(check, kf)
    f5_ring_checks(check, kf)
    f5_late_checks(check, kf)
    f5_budget_checks(check, kf)
    f5_stack_checks(check, kf)
    x1_effects_checks(check, kf)
    x2_budget_box_checks(check, kf)
    x2_removal_checks(check, kf)
    x3_stale_rect_checks(check, kf)
    x3_destroy_checks(check, kf)
    x3_window_checks(check, kf)
    x3_fastkeep_checks(check, kf)
    fx_fastkeep_past_end_checks(check, kf)
    fx_after_close_hint_checks(check, kf)
    c4_walk_checks(check, kf)
    c4_rows_checks(check, kf)
    c4_roles_checks(check, kf)
    c4_place_checks(check, kf)
    same_key_checks(check, kf)              # C4 FXa
    skip_list_checks(check, kf)             # AFX-2 (D65 item 1)
    af1_caps_checks(check, kf)              # ANIM AF1 (FIRMWARE.md §12.2-§12.5, §12.8-§12.10)
    af1_flow_checks(check, kf)
    af1_shrink_checks(check, kf)
    af1_map_checks(check, kf)
    af1_after_checks(check, kf)
    af1_refusal_checks(check, kf)
    af1_budget_checks(check, kf)
    af2_burn_checks(check, kf)              # ANIM AF2 (FIRMWARE.md §12.6, §12.9, §12.10, §12.12)
    af2_refusal_checks(check, kf)
    af2_budget_checks(check, kf)
    af2_acts_checks(check, kf)
    af2b_decay_checks(check, kf)            # ANIM AF2b (FIRMWARE.md §14.2, §14.3, §14.8, §14.9)
    af2b_refusal_checks(check, kf)
    af2b_budget_checks(check, kf)

    print("RESULT: " + ("all pass" if not fails else f"{fails} failure(s)"))
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
