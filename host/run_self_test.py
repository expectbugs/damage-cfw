#!/usr/bin/env python3
"""Run the drawing vectors through the self-test path (image mode 16) on the host harness.

Context: host/README.md. Damage FIRMWARE.md §3: the self-test runs a drawing message
against a scratch shadow with presents suppressed and reports the scratch's CRC-32.
This script proves, on the PC, that the self-test path gives the same CRC and the same
return code per step as the normal path the vectors' expectations were written from —
and that the live shadow and the panel never change while it runs. The same files run
through Damage's simulator (`ConformanceVectorTest`, the self-test form).

    python3 host/run_self_test.py                      # every drawing vector, both lenses
    python3 host/run_self_test.py v1-batch v1-copy     # a subset

Vectors that release the lease (v1-lease, v2-cachesize, v2-flags) are skipped: the self-test
needs the lease held throughout (an acquire inside a vector is fine: the runner holds one). C1 (Damage
FIRMWARE.md §5.10): a vector carrying an engine wake ({"wake": true}) or a mode-26 message — alone or
inside a batch — has no self-test form either (a step presents nothing, and a motion program in a step is
refused, 8): it is skipped by that rule, by name, and counted. A vector whose "features" key is not this build's is
not run (run_vectors.py's rule) and FAILS the run unless self_test_skips.json beside this file names it with its reason
(AFX-1, Damage decisions D62: the skip was silent, and a run that skipped everything it was given still passed); the
closing line counts the vectors run, those skipped by that list and those skipped otherwise. A cache write (mode 12, 19 or — C1, §5.9 — the deflated 25) inside a
vector is sent as a LIVE message, not a step — a step writing the cache
is refused by design, and the draws that follow read the live cache (13/14/17/18 do) — so
its return code is the normal path's and the scratch is untouched. The Phase 2 control ops
in a vector ({"flags": N}, {"cachesize": KiB}) go to the lens AT THEIR OWN POSITION, as they do
on the normal path: hoisting them all before the begin (as this did until 2026-09-16) is the same
sequence only while they all precede the first message, and a differential fuzz writes vectors
where they do not.
"""
import json, pathlib, subprocess, sys, zlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_vectors

BY_DESIGN = {k: v for k, v in json.loads((HERE / "self_test_skips.json").read_text()).items() if not k.startswith("_")}
SKIP = {"v1-lease"}          # the lapse inside it refuses the step itself, not the message: no self-test form
LIVE = (12, 19, 25)          # the cache writes: sent live, never in a step (25: C1, Damage FIRMWARE.md §5.9)
MOTION = 26                  # C1's mode 26: no self-test form (Damage FIRMWARE.md §5.10)
BIND = 27                    # C2's mode 27: refused 8 in a step (§6.3), so no self-test form either

def _modes(msg):
    """The mode bytes of one message: its own and, for a batch (mode 8: [8][count][len16 LE][sub]...,
    zlib_glue.c), each sub-message's, as far as its structure reads."""
    b = bytes.fromhex(msg)
    if not b: return []
    out = [b[0] & 0x7F]
    if out[0] == 8 and len(b) >= 2:
        pos = 2
        for _ in range(b[1]):
            if pos + 2 > len(b): break
            n = b[pos] | b[pos + 1] << 8
            pos += 2
            if n < 1 or pos + n > len(b): break
            out.append(b[pos] & 0x7F)
            pos += n
    return out

def no_form(vec):
    """Why a vector has no self-test form by rule (C1; C2: an input or page op, or a mode-27 message), or None."""
    for st in vec["steps"]:
        for op in st["ops"]:
            if "wake" in op: return "an engine wake"
            if "input" in op: return "an input op"
            if "page" in op: return "a page op"
            if "msg" in op and MOTION in _modes(op["msg"]): return "a mode-26 message"
            if "msg" in op and BIND in _modes(op["msg"]): return "a mode-27 message"
    return None
ZERO_CRC = f"{zlib.crc32(bytes(153600)) & 0xFFFFFFFF:08x}"
FC_ACQUIRE = bytes([ord('F'), ord('C'), 1, 5, 1, 0]).hex()

def run_lens(vec, lens):
    lines = [f"lens {lens}", "tick 1000", "control " + FC_ACQUIRE]
    # A release has no self-test form: the runner holds the lease throughout.
    for st in vec["steps"]:
        for op in st["ops"]:
            if "lease" in op and op["lease"] != "acquire": return None
    lines += ["msg 1000", "crc"]
    per_step = []
    for st in vec["steps"]:
        n = 0
        for op in st["ops"]:
            if "msg" in op:
                mode = int(op["msg"][:2], 16) & 0x7f
                lines.append(("msg " if mode in LIVE else "msg 1001") + op["msg"]); n += 1
            elif "tick" in op:
                lines.append(f"tick {int(op['tick'])}")
            elif "flags" in op:
                lines.append("settings " + run_vectors.damage_control(2, int(op["flags"])))
            elif "cachesize" in op:
                lines.append("settings " + run_vectors.damage_control(5, int(op["cachesize"])))
            elif "lease" in op:
                pass                                   # an acquire: the runner holds the lease throughout
            else:
                sys.exit(f"{vec['name']}: op {op} has no self-test form")
        lines += ["dmg", "crc"]
        per_step.append(n)
    r = subprocess.run([str(run_vectors.BIN)], input="\n".join(lines) + "\n", capture_output=True, text=True)
    if r.returncode != 0: sys.exit(f"{vec['name']} lens {lens}: harness exited {r.returncode}\n{r.stderr}")
    out = [l for l in r.stdout.splitlines() if l.strip() and not l.startswith("send ")]
    it = iter(out)
    begin_rc = next(it); assert begin_rc == "rc 0", begin_rc
    first = next(it).split(); assert first[0] == "crc"
    results = []
    for n in per_step:
        rcs = []
        for _ in range(n):
            l = next(it); assert l.startswith("rc "), l
            rcs.append(int(l.split()[1]))
        d = next(it).split(); assert d[0] == "dmg", d
        c = next(it).split(); assert c[0] == "crc", c
        ref = ([int(d[13]), int(d[14]), int(d[15])] if d[12] != "0" else [0, 0, 0]) + [int(d[2])]
        # Fields 21/22 are sent "both after a step" (Damage FIRMWARE.md §3), so before the first
        # one the record carries no CRC and the scratch is the zeroed shadow the begin allocated —
        # which is what the normal path's all-zero shadow hashes to. Every vector in the set draws
        # in its first step, so this only shows on a sequence that does not (2026-09-16 review).
        scratch = d[9] if d[7] != "0" else ZERO_CRC        # d[7] = steps since the begin
        results.append((scratch, rcs, c[1], c[4], ref))    # scratch crc, rcs, live shadow crc, presents, the refusal record
    return results

def main(argv):
    files = sorted(run_vectors.DEFAULT_DIR.glob("*.json"))
    if argv: files = [f for f in files if f.stem in argv]
    run_vectors.build()
    feats = run_vectors.build_features()
    bad = 0
    ran = 0
    skips = {"by name": [], "engine (C1) or input (C2)": [], "lease release": []}    # no self-test form, by rule
    listed, otherwise = [], []                         # skipped for features: named in self_test_skips.json, or not
    for f in files:
        vec = json.loads(f.read_text())
        if vec["name"] in SKIP:
            skips["by name"].append(vec["name"])
            print(f"  skip  {vec['name']} (by name: the lapse inside it refuses the step itself)"); continue
        sets = run_vectors.feature_sets(vec)
        if sets is not None and feats not in sets:
            if vec["name"] in BY_DESIGN:
                listed.append(vec["name"])
                print(f"  skip  {vec['name']} (written for features {sets}, this build reports {feats}; by design: "
                      f"{BY_DESIGN[vec['name']]})"); continue
            otherwise.append(vec["name"]); bad += 1
            print(f"  FAIL  {vec['name']}: not run — written for features {sets}, this build reports {feats}, and "
                  f"self_test_skips.json does not name it"); continue
        why = no_form(vec)
        if why:
            skips["engine (C1) or input (C2)"].append(vec["name"])
            print(f"  skip  {vec['name']} (no self-test form: {why})"); continue
        # C2 F2: a vector whose expectations are not filled yet (a frozen copy before run_vectors.py --write) has nothing
        # to compare with: it fails the run by name, and the run goes on (it ended in a KeyError)
        empty = [i for i, st in enumerate(vec["steps"]) if not all(k in st.get("expect", {}) for k in ("L", "R", "rc"))]
        if empty:
            bad += 1; print(f"  FAIL  {vec['name']}: steps {empty[:5]}{'…' if len(empty) > 5 else ''} have no expectation (not filled)"); continue
        bad_before = bad
        skipped = False
        for lens in ("L", "R"):
            res = run_lens(vec, lens)
            if res is None:
                skips["lease release"].append(vec["name"])
                print(f"  skip  {vec['name']} (a lease release inside it)"); skipped = True; break
            for i, (crc, rcs, live, presents, ref) in enumerate(res):
                exp = vec["steps"][i]["expect"]
                want_crc, want_rc, want_ref = exp[lens], exp["rc"][lens], exp.get("ref", {}).get(lens)
                # the refusal's copy sequence (ref[2]) is the live count, 0 here where nothing presents: not compared
                if crc != want_crc or rcs != want_rc or (want_ref is not None and (ref[0], ref[1], ref[3]) != (want_ref[0], want_ref[1], want_ref[3])):
                    bad += 1; print(f"  FAIL  {vec['name']} step {i} lens {lens}: scratch {crc} rc {rcs} ref {ref}, the normal path gives {want_crc} rc {want_rc} ref {want_ref}")
                if live != ZERO_CRC or presents != "0":
                    bad += 1; print(f"  FAIL  {vec['name']} step {i} lens {lens}: the live shadow changed ({live}) or a present happened ({presents})")
        if skipped: continue                           # a skipped vector ran nothing: no PASS line (2026-09-15 review)
        ran += 1
        if bad == bad_before: print(f"  PASS  {vec['name']}: {len(vec['steps'])} steps through the self-test, both lenses, nothing presented")
    if ran == 0: bad += 1; print("  FAIL  no vector ran through the self-test")
    print(f"  no self-test form, by rule {sum(len(v) for v in skips.values())}: " + "; ".join(f"{k} {len(v)}" for k, v in skips.items()))
    counts = (f"ran {ran}; skipped by self_test_skips.json {len(listed)}; skipped otherwise {len(otherwise)} (features not "
              f"this build's, {feats:#x}); no self-test form {sum(len(v) for v in skips.values())}")
    print(f"RESULT: {bad} mismatch(es) — {counts}" if bad else f"RESULT: the self-test path agrees with the normal path — {counts}")
    return 1 if bad else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
