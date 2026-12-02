#!/usr/bin/env python3
"""Build the x86 host harness and run conformance vectors through the patch sources' C.

Context: host/README.md. The vectors live in Damage (`~/damagewm/firmware/vectors/`,
format in Damage's FIRMWARE.md §9); Damage's Kotlin simulator runs the same files.

    python3 host/run_vectors.py                        # check every vector against its expectations
    python3 host/run_vectors.py --write                # fill the expectations from this C
    python3 host/run_vectors.py --dir PATH v1-cache    # one vector from another directory
    python3 host/run_vectors.py --glyphdiff            # C4 F1: every glyph draw drawn by C3's walk and the new one, compared
    python3 host/run_vectors.py --shrink old           # AF1: every SHRINK's kept columns by C3's writer (the map's twice-run)

A vector carrying "panel": true also has the panel's CRC — what the lens shows, which a
partial refresh (mode 24) updates only in its own rows — as "P" in every expectation.

Each vector runs once per lens in its own harness process (each lens has its own RAM
on the glasses). After every step the harness reports the shadow's CRC-32, the
return code of every message, the last image-lane refusal recorded (Damage
FIRMWARE.md §4, fields 23-25: mode byte, reason, copy sequence; zeros when none) and
the status register (field 4); --write stores them as the step's expectation:
    "expect": {"L": "<crc>", "R": "<crc>", "rc": {"L": [..], "R": [..]}, "ref": {"L": [m, r, s, st], "R": [m, r, s, st]}}
Ops in a step: {"tick": ms}, {"lease": "acquire"|"release"}, {"msg": HEX}, and — Phase 2 —
{"flags": N} (a FLAGS_SET of the whole set N), {"cachesize": KiB} (op 5), both sid-0x09
field-112 requests to the lens, and {"stock": true} (the stock compositor's own repaint).
Exit status is non-zero on any mismatch, a harness error, or a gate imbalance
(the display gate must be given back as often as it is taken).

C1 (Damage FIRMWARE.md §5.10; C1-decisions A.3). A step may also carry {"wake": true}: one engine wake
at the clock the last tick op set (the thread's plan, its gate try and queue put, then the display
task's copy hook and refresh, synchronously). A vector may carry a "features" key: the DamageCaps
feature bits (field 110's 3) it was written for. Such a vector runs only on a build reporting exactly
those bits (asked of the harness: `features`); on any other build it is not run, it is listed, and the
exit is non-zero (with --write its file is not written) — unless self_test_skips.json beside this file names
it with its reason (AFX-2, Damage decisions D65 item 1: one list, read by this script and run_self_test.py):
then it is listed as not run by design and does not fail the run. The closing line counts the vectors run,
those not run by design and those not run otherwise. Every step of a vector with the key gains:
    "N": ["<hex>", ...]   RIGHT's notify-114 bodies sent during the step, in send order, each with
                          fields 9 (µs) and 11 (uptime) dropped before the hex (a varint's length
                          varies, so zeroing would not be byte-stable); the left lens sends nothing
    "W": {"L": w, "R": w} each lens's planned wait after the step, from the pure plan at the step's
                          last clock: ticks; -1 for ever (nothing drawing); 0 when a step is due now
                          and no engine refresh is outstanding (the thread would act at once, not wait)
    "G": {"L": g, "R": g} each lens's field 17 (the cache generation) after the step
A vector without the key gets none of the three: v1 and v2 are build-neutral (C1-decisions A.1).

C2 (Damage FIRMWARE.md §6.10, §9; the build spec's 9.2 and 9.7 as ruled). A vector's "features" may be a list:
the builds it answers alike on; it runs on a build whose bits equal one of them. New ops:
    {"input": [devType, eventId, value]}   the record through the input hook on both lenses, or with
                                           "only": "L" on LEFT alone (a dropped inter-lens answer); the hook's
                                           return must be the stock dispatcher's (the host's stub answers 0x2A)
    {"page": true|false}                   true: the EvenHub page in front (the hook acts); false: a stock page
"N" gains RIGHT's notify-115 bodies, in send order among the 114s, each with fields 15 (uptime) and 16 (the
fire's µs) dropped. A vector all of whose feature sets carry bit 10 (written for a C2 build only) gains per step
    "K": {"L": n, "R": n}                  the stock dispatcher's calls in the step, per lens
Every vector with the key also fails the run (an error, not an expectation) if the stock dispatcher or a send
ran while the engine's busy word was held, or the dispatcher was handed another record or length.

C4 (Damage FIRMWARE.md §8.10). New op {"brightness": n}: both lenses' stock byte (0x20072DA8 + 1; 50 at start, the
stock gate held) set to n, any byte 0..255 (0x0046C1C8 stores 2..100, even; the byte is stock's, so 0 and 1 reach the
dip's floor at 2, F3X); it posts nothing. A vector all of whose feature
sets carry bit 13 gains per step
    "B": {"L": [..], "R": [..]}            the levels each lens posted through the stock brightness entry during the
                                           step, in order (telemetry 43 counts them, 42 holds the last)
A lens that posts in a vector without "B" fails the run (an error, not an expectation).
A vector may carry "same": [[i, j], ...] (Damage FIRMWARE.md §8.10; C4 FXa), pairs of its steps (0 <= i < j < steps)
whose answers must be equal: each lens's shadow CRC and, in a vector with "panel", each lens's panel CRC. It is
checked against this C's answers in every mode, never against the stored expectations alone; a pair that differs
fails the run, and with --write its file is not written. A malformed key is a harness error.

The environment variable DAMAGE_VECTORS, when set, names the vector directory in place of
DEFAULT_DIR — for this script and for run_self_test.py and test_damage_ext.py, which import it
(a build that runs beside work in Damage's tree reads a frozen copy of the vectors; --dir still
wins for this script).
"""
import json, os, pathlib, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
OBJ = ROOT / "obj"
BIN = OBJ / "cfw_host"
DEFAULT_DIR = (pathlib.Path(os.environ["DAMAGE_VECTORS"]) if os.environ.get("DAMAGE_VECTORS")
               else pathlib.Path.home() / "damagewm/firmware/vectors")
LEASE_OP = {"acquire": 5, "release": 6}
# AFX-2 (D65 item 1): the vectors that are not run on a build their "features" list does not name BY DESIGN, each with
# its reason; one list, read here and by run_self_test.py. Any other vector not run for its features fails the run.
BY_DESIGN = {k: v for k, v in json.loads((HERE / "self_test_skips.json").read_text()).items() if not k.startswith("_")}
FAST_FORCE = 0              # C3 F2 (Damage FIRMWARE.md §7.13): `--fast on|off` — every opening walk forced onto the fast
                            # DRAW path (1) or C2's (2), the shim's `fastforce`; the twice-run of every engine vector
SHRINK_OLD = False          # AF1 (Damage FIRMWARE.md §12.5): `--shrink old` — every SHRINK's kept columns written by C3's
                            # pixel-at-a-time writer (the shim's `shrinkold`, a host door), not the column map
GLYPH_DIFF = False          # C4 F1 (Damage FIRMWARE.md §8.8): `--glyphdiff` — C3's glyph walk and the new one run on every
GLYPH_DRAWS = [0]           # glyph draw of every vector (the shim's `glyphdiff`); a byte that differs fails the vector

def same_pairs(vec):
    """C4 (Damage FIRMWARE.md §8.10): a vector's "same" key as [(i, j)], [] without it; a malformed key ends the run."""
    if "same" not in vec: return []
    s, n = vec["same"], len(vec["steps"])
    if not isinstance(s, list) or not all(isinstance(q, list) and len(q) == 2 and all(type(x) is int for x in q)
                                          and 0 <= q[0] < q[1] < n for q in s):
        sys.exit(f"{vec['name']}: a \"same\" key is [[i, j], ...] with 0 <= i < j < {n} (its steps), got {s!r}")
    return [tuple(q) for q in s]

def same_problems(vec, gots):
    """C4 (§8.10): each "same" pair whose answers differ — the shadow's CRC per lens, the panel's with "panel"."""
    out = []
    for i, j in same_pairs(vec):
        for k in ("L", "R", "P"):
            if k in gots[i] and gots[i][k] != gots[j][k]:
                out.append(f"same [{i}, {j}]: {'the panel' if k == 'P' else 'the shadow of lens ' + k} differs: "
                           f"step {i} {gots[i][k]}, step {j} {gots[j][k]}")
    return out

def damage_control(op, arg):
    """A sid-0x09 request carrying field 112 ['D','M',1,op,argLo,argHi] (Damage FIRMWARE.md §3)."""
    body = b"DM" + bytes([1, op, arg & 0xFF, (arg >> 8) & 0xFF])
    return (bytes([0x08, 1, 0x10, 0]) + bytes([0x82, 0x07, len(body)]) + body).hex()

def build():
    OBJ.mkdir(exist_ok=True)
    cmds = [
        ["clang", "-m32", "-O1", "-g", "-DCFW_HOST", "-ffreestanding", "-fno-builtin",
         "-Wno-incompatible-library-redeclaration", "-c", str(HERE / "cfw_host_patches.c"), "-o", str(OBJ / "host_patches.o")],
        ["clang", "-m32", "-O1", "-g", "-Wall", "-c", str(HERE / "cfw_host_shim.c"), "-o", str(OBJ / "host_shim.o")],
        ["clang", "-m32", "-no-pie", str(OBJ / "host_patches.o"), str(OBJ / "host_shim.o"), "-lz", "-o", str(BIN)],
    ]
    for c in cmds:
        r = subprocess.run(c, capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(f"host build failed: {' '.join(c)}\n{r.stderr}")
        if r.stderr.strip():
            print(r.stderr.strip(), file=sys.stderr)

def feature_sets(vec):
    """The DamageCaps feature sets a vector answers alike on (Damage FIRMWARE.md §9): its "features" key, a number or
    (C2, the build spec's 9.2 as ruled) a list of numbers; None for a vector without the key."""
    if "features" not in vec: return None
    f = vec["features"]
    return [int(x) for x in f] if isinstance(f, list) else [int(f)]

def build_features():
    """The DamageCaps feature bits the built harness reports (the `features` command)."""
    r = subprocess.run([str(BIN)], input="features\n", capture_output=True, text=True)
    out = r.stdout.split()
    if r.returncode != 0 or len(out) != 2 or out[0] != "features":
        sys.exit(f"the harness did not answer `features`: rc {r.returncode} {r.stdout!r} {r.stderr!r}")
    return int(out[1])

def _varint(b, i):
    v = s = 0
    while True:
        if i >= len(b): raise ValueError("a varint runs past the end")
        c = b[i]; i += 1
        v |= (c & 0x7F) << s; s += 7
        if not c & 0x80: return v, i

def _fields(b):
    """Top-level protobuf fields of b as (field, wire type, value, raw bytes of the whole field)."""
    out, i = [], 0
    while i < len(b):
        start = i
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0: v, i = _varint(b, i)
        elif wt == 2:
            n, i = _varint(b, i)
            if i + n > len(b): raise ValueError("a length-delimited field runs past the end")
            v, i = b[i:i + n], i + n
        elif wt == 5: v, i = b[i:i + 4], i + 4
        elif wt == 1: v, i = b[i:i + 8], i + 8
        else: raise ValueError(f"wire type {wt}")
        out.append((f, wt, v, b[start:i]))
    return out

NOTIFY_FIELD = 114          # G2SettingPackage field 114 DamageMotion (Damage FIRMWARE.md §5.8)
NOTIFY_MASKED = (9, 11)     # the step-drawing µs and the uptime: dropped before the hex (C1-decisions A.3)
APPLIED_FIELD = 115         # C2: field 115 DamageApplied (Damage FIRMWARE.md §6.5)
APPLIED_MASKED = (15, 16)   # the uptime and the fire's µs: dropped, not zeroed (C1's A.3 rule)
MASKED = {NOTIFY_FIELD: NOTIFY_MASKED, APPLIED_FIELD: APPLIED_MASKED}
DISPATCH_RV = 0x2A          # the host's stock-dispatcher stub answers this (cfw_host_shim.c h_dispatch)
FEATURE_BIND = 1 << 10      # DamageCaps bit 10, C2 (FIRMWARE.md §6.8)
FEATURE_PULSE = 1 << 13     # DamageCaps bit 13, C4 (FIRMWARE.md §8.7): a step's "B"

def notify_body(package_hex):
    """The masked notify-114 or notify-115 body of one sent package, or None when it carries neither."""
    pkg = _fields(bytes.fromhex(package_hex))
    kinds = [f for f, wt, v, _ in pkg if f in MASKED]
    if not kinds: return None
    if len(kinds) != 1 or any(f in MASKED and wt != 2 for f, wt, _, _ in pkg):
        raise ValueError(f"a package with {len(kinds)} field-114/115 bodies: {package_hex}")
    field = kinds[0]
    body = [v for f, wt, v, _ in pkg if f == field][0]
    kept = b""
    for f, wt, _, raw in _fields(body):
        if wt != 0: raise ValueError(f"notify field {f} is not a varint: {package_hex}")
        if f not in MASKED[field]: kept += raw
    return kept.hex()

def run_lens(vec, lens):
    """Returns (crcs, rcs, refs, panel CRCs, notes, extras) per step; extras[i] = (N, W, G) for a vector
    carrying a "features" key, else None."""
    c1 = "features" in vec
    sets = feature_sets(vec)
    c2 = bool(sets) and all(s & FEATURE_BIND for s in sets)      # written for a bit-10 build only: "K"
    c4 = bool(sets) and all(s & FEATURE_PULSE for s in sets)     # C4: written for a bit-13 build only: "B"
    lines = [f"lens {lens}"] + ([f"fastforce {FAST_FORCE}"] if FAST_FORCE else []) + (["glyphdiff 1"] if GLYPH_DIFF else []) + \
            (["shrinkold 1"] if SHRINK_OLD else [])
    per_step = []
    for st in vec["steps"]:
        msgs = wakes = inputs = 0
        for op in st["ops"]:
            if "tick" in op:
                lines.append(f"tick {int(op['tick'])}")
            elif "lease" in op:
                nonce = 1
                lines.append("control " + bytes([ord('F'), ord('C'), 1, LEASE_OP[op["lease"]], nonce, 0]).hex())
            elif "msg" in op:
                lines.append(f"msg {op['msg']}")
                msgs += 1
            elif "flags" in op:
                lines.append("settings " + damage_control(2, int(op["flags"])))
            elif "cachesize" in op:
                lines.append("settings " + damage_control(5, int(op["cachesize"])))
            elif "stock" in op:
                # the stock compositor's own repaint (Damage FIRMWARE.md §9): its copy puts stock
                # content in the framebuffer and the refresh that follows sends it to the panel
                lines.append("refresh")
            elif "wake" in op:
                if op["wake"] is not True: sys.exit(f"{vec['name']}: a wake op is {{\"wake\": true}}, got {op}")
                lines.append("wake")                      # one engine wake (Damage FIRMWARE.md §5.10)
                wakes += 1
            elif "input" in op:
                # C2 (§6.10): the record through the hook, on both lenses or, with "only": "L", on LEFT alone
                rec, only = op["input"], op.get("only")
                if (not isinstance(rec, list) or len(rec) != 3 or set(op) - {"input", "only"} or only not in (None, "L", "R")
                        or not all(isinstance(x, int) and 0 <= x <= 0xFFFFFFFF for x in rec) or rec[0] > 0xFFFF):
                    sys.exit(f"{vec['name']}: an input op is {{\"input\": [devType, eventId, value]}} (\"only\": \"L\"), got {op}")
                if only is None or only == lens:
                    lines.append(f"input {rec[0]} {rec[1]} {rec[2]}")
                    inputs += 1
            elif "brightness" in op:
                # C4 (§8.10): both lenses' stock byte (0x20072DA8 + 1) set to n, as 0x0046C1C8 stores it; nothing posted
                n = op["brightness"]
                if len(op) != 1 or not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 255:
                    sys.exit(f"{vec['name']}: a brightness op is {{\"brightness\": n}}, n a byte (0..255), got {op}")
                lines.append(f"brightness {n}")
            elif "page" in op:
                if op["page"] not in (True, False) or len(op) != 1:
                    sys.exit(f"{vec['name']}: a page op is {{\"page\": true|false}}, got {op}")
                lines.append(f"page {1 if op['page'] else 0}")   # true: the EvenHub page in front (C2-decisions G.1)
            else:
                sys.exit(f"{vec['name']}: unknown op {op}")
        lines.append("crc")
        lines.append("dmg")
        if c1: lines += ["plan", "kcount", "sendword"]
        per_step.append((msgs, wakes, inputs))
    if FAST_FORCE == 1: lines.append("fastfall")      # C3 F2: no draw found its kept start below its first row
    if GLYPH_DIFF: lines.append("glyphdiff")          # C4 F1: the glyph draws both walks drew, and their mismatches
    r = subprocess.run([str(BIN)], input="\n".join(lines) + "\n", capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"{vec['name']} lens {lens}: harness exited {r.returncode}\n{r.stderr}")
    out = [l for l in r.stdout.splitlines() if l.strip()]
    errors = [l for l in out if l.startswith("error")]
    if errors:
        sys.exit(f"{vec['name']} lens {lens}: {errors}")
    crcs, rcs, refs, panels, notes, extras = [], [], [], [], [], []
    if GLYPH_DIFF:
        gd = out.pop().split()
        if gd[0] != "glyphdiff" or gd[2] != "0": notes.append(f"the two glyph walks drew different bytes ({' '.join(gd)})")
        GLYPH_DRAWS[0] += int(gd[1])
    if FAST_FORCE == 1:
        ff = out.pop()
        if ff != "fastfall 0": notes.append(f"the fast path fell back to the stream's start ({ff}): a kept start below a shown row")
    it = iter(out)
    for i, (n_msgs, n_wakes, n_inputs) in enumerate(per_step):
        # everything a step's ops answer comes before its "crc" line: an "rc" per message, a "wake" per
        # wake, an "input" per input, and any "send" (a control op's reply, a presented notify, a notify 114 or
        # 115) in send order
        step_rcs, sends, waits, hooks, posts = [], [], [], [], []
        while True:
            l = next(it)
            if l.startswith("crc "): break
            if l.startswith("rc "): step_rcs.append(int(l.split()[1]))
            elif l.startswith("bright "): posts.append(int(l.split()[1]))   # C4: a level this lens posted (§8.10 "B")
            elif l.startswith("send "): sends.append(l.split()[3] if len(l.split()) > 3 else "")
            elif l.startswith("wake "): waits.append(int(l.split()[1]))
            elif l.startswith("input "): hooks.append(int(l.split()[1]))
            else: sys.exit(f"{vec['name']} lens {lens} step {i}: unexpected harness line {l!r}")
        if len(step_rcs) != n_msgs or len(waits) != n_wakes or len(hooks) != n_inputs:
            sys.exit(f"{vec['name']} lens {lens} step {i}: {len(step_rcs)} rc for {n_msgs} messages, "
                     f"{len(waits)} wake answers for {n_wakes} wakes, {len(hooks)} hook answers for {n_inputs} inputs")
        if any(h != DISPATCH_RV for h in hooks):
            sys.exit(f"{vec['name']} lens {lens} step {i}: the input hook returned {hooks}, not the stock dispatcher's {DISPATCH_RV}")
        if any(w == -2 for w in waits):
            sys.exit(f"{vec['name']} lens {lens} step {i}: a wake found no context")
        c = l.split()
        takes, gives = map(int, c[6].split("/"))
        if takes != gives:
            notes.append(f"step {i}: gate taken {takes} times, given {gives}")
        d = next(it).split()
        assert d[0] == "dmg", d
        crcs.append(c[1])
        panels.append(c[10])                              # what the lens shows (Damage FIRMWARE.md §9)
        rcs.append(step_rcs)
        refs.append(([int(d[13]), int(d[14]), int(d[15])] if d[12] != "0" else [0, 0, 0]) + [int(d[2])])
        if c1:
            p = next(it).split()
            assert p[0] == "plan", p
            act, wait = int(p[1]), int(p[2])
            k = next(it).split()
            assert k[0] == "kcount", k
            w = next(it).split()
            assert w[0] == "sendword", w
            if int(k[2]) or int(k[3]) or int(w[2]):
                sys.exit(f"{vec['name']} lens {lens} step {i}: the stock dispatcher ran {k[2]} time(s) with the engine's word"
                         f" held and was handed {k[3]} other record(s); {w[2]} send(s) ran with the word held")
            try:
                bodies = [b for b in (notify_body(h) for h in sends) if b is not None]
            except ValueError as e:
                sys.exit(f"{vec['name']} lens {lens} step {i}: {e}")
            extras.append((bodies, 0 if act else wait, int(d[3]), int(k[1]) if c2 else None, posts if c4 else None))
        else:
            extras.append(None)
        if posts and not c4:
            sys.exit(f"{vec['name']} lens {lens} step {i}: the lens posted brightness {posts} in a vector without bit 13's \"B\"")
    return crcs, rcs, refs, panels, notes, extras

def main(argv):
    args = list(argv)
    write = "--write" in args
    if write: args.remove("--write")
    global FAST_FORCE, GLYPH_DIFF, SHRINK_OLD
    if "--shrink" in args:
        i = args.index("--shrink"); SHRINK_OLD = {"old": True, "map": False}[args[i + 1]]; del args[i:i + 2]
        if write: sys.exit("--shrink checks the filled expectations; it never writes them")
    if "--glyphdiff" in args:
        args.remove("--glyphdiff"); GLYPH_DIFF = True
        if write: sys.exit("--glyphdiff checks the filled expectations; it never writes them")
    if "--fast" in args:
        i = args.index("--fast"); FAST_FORCE = {"on": 1, "off": 2}[args[i + 1]]; del args[i:i + 2]
        if write: sys.exit("--fast checks the filled expectations; it never writes them")
    vdir = DEFAULT_DIR
    if "--dir" in args:
        i = args.index("--dir"); vdir = pathlib.Path(args[i + 1]); del args[i:i + 2]
    files = sorted(vdir.glob("*.json"))
    if args: files = [f for f in files if f.stem in args]
    if not files: sys.exit(f"no vectors in {vdir}")
    build()
    feats = build_features()
    bad = 0
    ran = 0
    not_run, by_design = [], []
    for f in files:
        bad_before = bad
        vec = json.loads(f.read_text())
        sets = feature_sets(vec)
        if sets is not None and feats not in sets:
            # a vector written for other feature bits is neither filled nor compared here: not a pass — unless
            # self_test_skips.json names it, with its reason (AFX-2): then it is not run by design and fails nothing
            if vec["name"] in BY_DESIGN:
                by_design.append(vec["name"])
                print(f"  not run by design  {vec['name']}: written for features {sets}, this build reports {feats}; "
                      f"{BY_DESIGN[vec['name']]}")
                continue
            not_run.append(vec["name"])
            print(f"  NOT RUN  {vec['name']}: written for features {sets}, this build reports {feats}")
            continue
        ran += 1
        same_pairs(vec)                                   # C4: a malformed "same" key stops the run before it runs
        res = {lens: run_lens(vec, lens) for lens in ("L", "R")}
        gots = []
        for lens, r in res.items():
            for n in r[4]:
                print(f"  FAIL  {vec['name']} {lens}: {n}"); bad += 1
        for i, st in enumerate(vec["steps"]):
            got = {"L": res["L"][0][i], "R": res["R"][0][i], "rc": {"L": res["L"][1][i], "R": res["R"][1][i]},
                   "ref": {"L": res["L"][2][i], "R": res["R"][2][i]}}
            # a vector marked "panel" is compared on what the lens SHOWS as well as on the shadow:
            # a partial refresh (mode 24) transfers only its own rows (Damage FIRMWARE.md §9)
            if vec.get("panel"): got["P"] = {"L": res["L"][3][i], "R": res["R"][3][i]}
            if "features" in vec:
                # C1 (Damage FIRMWARE.md §5.10, C1-decisions A.3): RIGHT's notify bodies, each lens's
                # planned wait and field 17. The left lens sends nothing (the stock sender's lens rule).
                if res["L"][5][i][0]:
                    print(f"  FAIL  {vec['name']} step {i}: the left lens sent a notify 114 or 115"); bad += 1
                got["N"] = res["R"][5][i][0]
                got["W"] = {"L": res["L"][5][i][1], "R": res["R"][5][i][1]}
                got["G"] = {"L": res["L"][5][i][2], "R": res["R"][5][i][2]}
                if res["R"][5][i][3] is not None:
                    got["K"] = {"L": res["L"][5][i][3], "R": res["R"][5][i][3]}   # C2: the stock dispatcher's calls
                if res["R"][5][i][4] is not None:
                    got["B"] = {"L": res["L"][5][i][4], "R": res["R"][5][i][4]}   # C4: the levels each lens posted (§8.10)
            gots.append(got)
            if write:
                st["expect"] = got
            elif st.get("expect") != got:
                bad += 1
                print(f"  FAIL  {vec['name']} step {i}: expected {st.get('expect')} got {got}")
        same_bad = same_problems(vec, gots)               # C4 (§8.10): this C's answers at the "same" pairs
        for m in same_bad:
            print(f"  FAIL  {vec['name']} {m}"); bad += 1
        if write and same_bad:
            print(f"  NOT WRITTEN  {f.name}: {len(same_bad)} \"same\" pair answer(s) differ")
        elif write:
            f.write_text(json.dumps(vec, indent=1) + "\n")
            print(f"  wrote {f.name}: {len(vec['steps'])} steps")
        elif bad == bad_before:
            # `bad` is cumulative: reading it bare meant one early mismatch silenced the PASS line
            # of every vector after it, so nothing said the rest had run (2026-09-15, the third
            # review; run_self_test.py already had this shape)
            print(f"  PASS  {vec['name']}: {len(vec['steps'])} steps, both lenses"
                  + (f", {len(same_pairs(vec))} \"same\" pair(s) equal" if same_pairs(vec) else ""))
    if not_run:
        print(f"  {len(not_run)} vector(s) NOT RUN (written for other feature bits than this build's {feats}): "
              + ", ".join(not_run))
    counts = (f"ran {ran}; not run by design {len(by_design)} (self_test_skips.json); not run otherwise {len(not_run)} "
              f"(features not this build's, {feats:#x})")
    if bad or not_run:
        print(f"RESULT: {bad} mismatch(es), {len(not_run)} not run — {counts}"); return 1
    if GLYPH_DIFF: print(f"  note  --glyphdiff: {GLYPH_DRAWS[0]} glyph draws on both lenses drawn by both walks, no byte different")
    print("RESULT: " + ("expectations written" if write else "every vector matches") + f" — {counts}")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
