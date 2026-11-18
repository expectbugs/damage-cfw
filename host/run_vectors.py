#!/usr/bin/env python3
"""Build the x86 host harness and run conformance vectors through the patch sources' C.

Context: host/README.md. The vectors live in Damage (`~/damagewm/firmware/vectors/`,
format in Damage's FIRMWARE.md §9); Damage's Kotlin simulator runs the same files.

    python3 host/run_vectors.py                        # check every vector against its expectations
    python3 host/run_vectors.py --write                # fill the expectations from this C
    python3 host/run_vectors.py --dir PATH v1-cache    # one vector from another directory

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
exit is non-zero (with --write its file is not written). Every step of a vector with the key gains:
    "N": ["<hex>", ...]   RIGHT's notify-114 bodies sent during the step, in send order, each with
                          fields 9 (µs) and 11 (uptime) dropped before the hex (a varint's length
                          varies, so zeroing would not be byte-stable); the left lens sends nothing
    "W": {"L": w, "R": w} each lens's planned wait after the step, from the pure plan at the step's
                          last clock: ticks; -1 for ever (nothing drawing); 0 when a step is due now
                          and no engine refresh is outstanding (the thread would act at once, not wait)
    "G": {"L": g, "R": g} each lens's field 17 (the cache generation) after the step
A vector without the key gets none of the three: v1 and v2 are build-neutral (C1-decisions A.1).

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

def notify_body(package_hex):
    """The masked notify-114 body of one sent package, or None when the package carries no field 114."""
    pkg = _fields(bytes.fromhex(package_hex))
    bodies = [v for f, wt, v, _ in pkg if f == NOTIFY_FIELD]
    if not bodies: return None
    if len(bodies) != 1 or any(f == NOTIFY_FIELD and wt != 2 for f, wt, _, _ in pkg):
        raise ValueError(f"a package with {len(bodies)} field-114 bodies: {package_hex}")
    kept = b""
    for f, wt, _, raw in _fields(bodies[0]):
        if wt != 0: raise ValueError(f"notify field {f} is not a varint: {package_hex}")
        if f not in NOTIFY_MASKED: kept += raw
    return kept.hex()

def run_lens(vec, lens):
    """Returns (crcs, rcs, refs, panel CRCs, notes, extras) per step; extras[i] = (N, W, G) for a vector
    carrying a "features" key, else None."""
    c1 = "features" in vec
    lines = [f"lens {lens}"]
    per_step = []
    for st in vec["steps"]:
        msgs = wakes = 0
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
            else:
                sys.exit(f"{vec['name']}: unknown op {op}")
        lines.append("crc")
        lines.append("dmg")
        if c1: lines.append("plan")
        per_step.append((msgs, wakes))
    r = subprocess.run([str(BIN)], input="\n".join(lines) + "\n", capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"{vec['name']} lens {lens}: harness exited {r.returncode}\n{r.stderr}")
    out = [l for l in r.stdout.splitlines() if l.strip()]
    errors = [l for l in out if l.startswith("error")]
    if errors:
        sys.exit(f"{vec['name']} lens {lens}: {errors}")
    crcs, rcs, refs, panels, notes, extras = [], [], [], [], [], []
    it = iter(out)
    for i, (n_msgs, n_wakes) in enumerate(per_step):
        # everything a step's ops answer comes before its "crc" line: an "rc" per message, a "wake" per
        # wake, and any "send" (a control op's reply, a presented notify, a notify 114) in send order
        step_rcs, sends, waits = [], [], []
        while True:
            l = next(it)
            if l.startswith("crc "): break
            if l.startswith("rc "): step_rcs.append(int(l.split()[1]))
            elif l.startswith("send "): sends.append(l.split()[3] if len(l.split()) > 3 else "")
            elif l.startswith("wake "): waits.append(int(l.split()[1]))
            else: sys.exit(f"{vec['name']} lens {lens} step {i}: unexpected harness line {l!r}")
        if len(step_rcs) != n_msgs or len(waits) != n_wakes:
            sys.exit(f"{vec['name']} lens {lens} step {i}: {len(step_rcs)} rc for {n_msgs} messages, "
                     f"{len(waits)} wake answers for {n_wakes} wakes")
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
            try:
                bodies = [b for b in (notify_body(h) for h in sends) if b is not None]
            except ValueError as e:
                sys.exit(f"{vec['name']} lens {lens} step {i}: {e}")
            extras.append((bodies, 0 if act else wait, int(d[3])))
        else:
            extras.append(None)
    return crcs, rcs, refs, panels, notes, extras

def main(argv):
    args = list(argv)
    write = "--write" in args
    if write: args.remove("--write")
    vdir = DEFAULT_DIR
    if "--dir" in args:
        i = args.index("--dir"); vdir = pathlib.Path(args[i + 1]); del args[i:i + 2]
    files = sorted(vdir.glob("*.json"))
    if args: files = [f for f in files if f.stem in args]
    if not files: sys.exit(f"no vectors in {vdir}")
    build()
    feats = build_features()
    bad = 0
    not_run = []
    for f in files:
        bad_before = bad
        vec = json.loads(f.read_text())
        sets = feature_sets(vec)
        if sets is not None and feats not in sets:
            # a vector written for other feature bits is neither filled nor compared here: not a pass
            not_run.append(vec["name"])
            print(f"  NOT RUN  {vec['name']}: written for features {sets}, this build reports {feats}")
            continue
        res = {lens: run_lens(vec, lens) for lens in ("L", "R")}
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
                    print(f"  FAIL  {vec['name']} step {i}: the left lens sent a notify 114"); bad += 1
                got["N"] = res["R"][5][i][0]
                got["W"] = {"L": res["L"][5][i][1], "R": res["R"][5][i][1]}
                got["G"] = {"L": res["L"][5][i][2], "R": res["R"][5][i][2]}
            if write:
                st["expect"] = got
            elif st.get("expect") != got:
                bad += 1
                print(f"  FAIL  {vec['name']} step {i}: expected {st.get('expect')} got {got}")
        if write:
            f.write_text(json.dumps(vec, indent=1) + "\n")
            print(f"  wrote {f.name}: {len(vec['steps'])} steps")
        elif bad == bad_before:
            # `bad` is cumulative: reading it bare meant one early mismatch silenced the PASS line
            # of every vector after it, so nothing said the rest had run (2026-09-15, the third
            # review; run_self_test.py already had this shape)
            print(f"  PASS  {vec['name']}: {len(vec['steps'])} steps, both lenses")
    if not_run:
        print(f"  {len(not_run)} vector(s) NOT RUN (written for other feature bits than this build's {feats}): "
              + ", ".join(not_run))
    if bad or not_run:
        print(f"RESULT: {bad} mismatch(es), {len(not_run)} not run"); return 1
    print("RESULT: " + ("expectations written" if write else "every vector matches"))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
