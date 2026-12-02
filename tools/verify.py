#!/usr/bin/env python3
"""Offline verification of the Damage build of the G2 custom firmware, before any
flashing conversation. Needs no network and no glasses. Stdlib only.

Context: this repo is a fork of the published g2flash firmware build for Adam's own
glasses (see DAMAGE.md). The stock image is Even's, fetched by build_cfw.sh; the
patch list turns it into the custom image. This script proves, on this machine:

  1. the stock image is the base the committed patch set pins
  2. the committed patch set reproduces its pinned output, and build_cfw.sh pins the same hash
  3. the local clang regenerates the committed patch set exactly (reproducibility; --no-regen skips)
  4. the appended code block has no Thumb-bit defect (openCFW's thumb_branch_audit.py, which reads only the adjacent
     movw/movt -> bx|blx triple); and (C4 FXa) every bx/blx through a register in the built object whose register
     holds a constant on some path — a movw/movt pair paired by register across whatever lies between them, a
     literal-pool word, a move or add of one, read along every path — has bit 0 set and lands in the stock main
     app's code (the PULSE post at 0x007ACCA0, a split pair, is one: Damage FIRMWARE.md §8.6)
  5. the main app fits below the OTA flag with its preamble length bumped to match
     (the flasher's own check_mainapp_fits_mram, not a reimplementation); and (the C2 flash
     review, reader A's A4 (a)) every checksum and size the header stores, recomputed by this
     file's own code, which must first reproduce every value the stock image stores (Even's):
     the main app's preamble CRC-32 over payload[8:ps] — the one the boot program tests at the
     next start, which the flasher does not check — each component's TOC and subheader CRC-32C,
     each TOC size against ps + 128, each payload inside the file and the main app's ending at
     the file's end, and the preamble's top byte against the stock image's
  6. (A4 (b)) every patch classed by its file offset in the stock container, never by its
     description, and listed in file order: a code site (inside the main app's code past its
     preamble), the one append (at the payload's end), or one of the header fields the append
     changes, named with its reason in NAMED_OUTSIDE_CODE; any other patch FAILS (one in
     components 0 to 4, the container's header, a subheader's other fields, the preamble's
     other words), and so does a named field not written exactly once;
     the list of changed sites, each with its run address and, when the decompile
     corpus is present, the function it sits in — the review aid for FORK.md's
     "no boot-path sites" rule — and each code site compared with the installed
     build's (the patch set at --installed REF, default the branch `c3`, whose pin
     is the image on the glasses since 2026-11-20): a code site the installed build does not have FAILS
     (FORK.md §3.1: a new site is reviewed by a person and the reference moved once it
     is installed); a site whose bytes changed is listed, not judged by its bytes — but every
     code site that is a BL or B.W prints the symbol its branch lands on in the built object
     (the sources compiled as for steps 7 and 8; C1-R2 A-N3), and FAILS unless it lands on a
     function's entry in the built block (a redirect into a function's middle or out of the
     block): a person reads the symbols against FORK.md §3.1; (C1-R5 A-N6) and FAILS unless it
     lands on the function its description names ("bl NAME", "b.w NAME"), and a site that is a BL or
     B.W on the installed build must still be one, of the same kind, its description naming the
     same target; (C1-R6 note 5d) any other code site whose bytes differ from the installed build's
     FAILS unless it is named, with its reason, in NAMED_BYTE_CHANGES
  7. the display task's stack (Damage FIRMWARE.md §5.2, §5.10; HANDOFF §81 ruling 6):
     the patch sources compiled again with the build's flags plus -fstack-usage into a
     temporary directory (the code must equal the committed block: codegen unchanged),
     the copy hook's frame, its static callees' deepest chains (bl and branches to other
     functions; calls through a register are listed, not followed), the hook's stock path
     a tail call `bx r0` to 0x0046CA15 with its frame released, and the task's worst path
     56 + hook + max(stock copy chain, deepest callee) + exception frames against 0x800;
     Damage's own callee chain under the hook within the stock copy's chain (§5.2's
     estimate, so the engine path never sets a new worst; C1-R1 item 5); and the engine
     thread's own stack (C1-R1 item 6): its Damage frames, the stock code it calls at a
     constant address walked statically in the stock image as far as direct calls go
     (bl followed, b followed as flow, the sp tracked; calls through a register, calls
     outside the image and recursion listed, not followed) and the exception frames,
     against its stack; (C1-R5 A-N7) a call through a register in Damage's own code under
     the thread whose constant is not found FAILS, and the copy hook and the refresh hook,
     with the stock code they call walked the same way, are each checked against
     0x800 - 56 - 212; (C1-R6 A6-2) the object is disassembled with its relocations, so a call to
     a global function is in every call graph, a call whose target is not read FAILS, a call
     register's constant is read along every path (resolved only when every path gives the one
     constant), and RECORD_CALLS binds only to the call loaded through the record's entry
  8. the masked section (Damage FIRMWARE.md §5.11 row 3; COMMON's bound): every
     function of that object holding `msr basepri` is disassembled (llvm-objdump) and
     printed; between each raise and its restore there must be a test and a write and no
     call (bl, blx, svc), no return and no branch that leaves the section; and (C1-R2 A-N2)
     the load AND the store of the engine's busy word itself (its offset from a probe compile
     of cfw_context.h) inside each section; every other store to that word in the build is
     listed, and one that is not an exclusive store (a claim's or a let-down's compare-
     exchange) outside the masked section FAILS; (C1-R5 A-S2) what a register holds is read
     back along the function's control flow (every path, through moves, adds, writeback and
     stack spills), a store of the word's width at offset 0 through a register that walk
     cannot read FAILS, every exclusive store to the word must have a compare-exchange's
     shape (an ldrex of it, the value tested against IDLE or ACTIVE, the other value
     stored on the equal side), and in the sources the word is named only in the claim and
     the let-down (as an __atomic_compare_exchange_n's word), in damage_engine_decide, and
     in its declaration; (C1-R6) the raise's value and the saved register are read along
     every path, a branch or call from outside into a section FAILS (note 5c), the word's
     address is taken only as a compare-exchange's word, and a call made while an argument
     register its callee reads holds the word's address FAILS (A6-1); (C2 F0, the resolver's four
     known limits) a table branch or other computed jump anywhere in the object FAILS (its targets
     get no edge); a store over the word's own offset through a register the walk cannot read
     FAILS, a store-multiple is placed like any store, and a store-release or vector store off sp
     FAILS; a stack slot is written by a store through a copy of sp (read exactly when one `str`
     covers it; a forward pass follows which registers and slots hold sp plus an offset), by a
     move of sp, and, once the function takes the address of an object at or below the slot,
     by a call; a load through a copy of sp reads its slot (a copy laundered through memory or
     a callee is not followed); a register written besides the first operand
     (umull's RdHi and the other two-result forms, an ldm or stm writeback, an svc) is written;
     (C2 F0b, the focused read before F1) a register that holds a copy of sp on some paths only is
     never read as one (the one write of a slot, a load's one value); up to 8 offsets are kept where
     paths meet before a value is read as an index; a copy moves with sp; what a store through a copy
     of an offset not read, or a call, may reach is read from the least offset that copy, or the copies
     the call can read, may hold (a register added to a copy is read as an index, not below it); an
     instruction other than an entry or nop with no predecessor FAILS; every store form step 8 does
     not decode FAILS, through sp too, and an svc is a call; a store over the word's offset through a
     base read as anything but the struct's is not placed; and the call arguments the stack reading
     leaves unread are counted, listed and held to the number recorded with the pin (UNREAD_ARGS)

    python3 tools/verify.py                       # stock image at ./g2_2.2.6.10.bin
    python3 tools/verify.py --selftest            # steps 7 and 8's readers on synthetic code; steps 5 and 6's
                                                  # header checks and classes on the stock image, each made to FAIL
    python3 tools/verify.py --stock PATH --no-regen
    python3 tools/verify.py --installed REF       # compare the sites with another ref's patch set

Exit status is non-zero if any check fails. A pass does NOT authorise flashing:
that takes Adam's in-the-moment go and the dry-run staircase (DAMAGE.md).
"""
import hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, tempfile, zlib, importlib.util

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATCHES = ROOT / "patches"
PATCH_JSON = PATCHES / "cfw_patches.json"
BUILD_SH = ROOT / "build_cfw.sh"
FLASHER = ROOT / "g2flash.py"
DEFAULT_STOCK = ROOT / "g2_2.2.6.10.bin"
DEFAULT_AUDIT = pathlib.Path.home() / "damagewm/reference/evenRealities-openCFW/g2/tools/thumb_branch_audit.py"
DEFAULT_CORPUS = pathlib.Path.home() / "damagewm/reference/evenRealities-openCFW/g2/research/corpus/apollo-main/ghidra/decomp/functions.jsonl"
DEFAULT_INSTALLED = "c3"                # the branch whose pin is the image installed on the glasses (C3, 58741c4a…, both
                                        # lenses since 2026-11-20; C4 FXa, decisions D30); `--installed c2` compares with C2
LLVM_OBJDUMP = ["llvm-objdump", "/usr/lib/llvm/22/bin/llvm-objdump"]
LLVM_OBJCOPY = ["llvm-objcopy", "/usr/lib/llvm/22/bin/llvm-objcopy"]

# Step 7's figures (Damage FIRMWARE.md §5.2's table, graded there):
TASK_STACK = 0x800        # V: the display task FUN_00473C44's stack, attr 0x0075381C, created at 0x00473962
TASK_FRAME = 56           # V: its frame at the copy call (push {r4,lr}; sub sp,#0x30)
STOCK_COPY_CHAIN = 1512   # I: the stock copy FUN_0046CA14's deepest static chain (an 832-B log formatter, FUN_0044D25C)
EXC_FRAMES = 212          # V (C3-decisions M, read at instruction level on the installed image): what an exception
                          # and a context switch leave on a task's own stack at its deepest point. Tasks run on the
                          # PSP (CONTROL = 2 at the first task's start, 0x005FA066); an exception taken in a task
                          # stacks its hardware frame there — 104 B with FP state live, ASPEN set (FPCCR |= 0xC0000000
                          # at 0x004420B4; am_hal's writer 0x0044B07E keeps bit 31), FPCCR.TS never set, the image
                          # secure only (EXC_RETURN 0xFFFFFFFD, 0x004421D4) — plus at most 4 B of alignment; the
                          # handler and every nested exception then run on the MSP. A switch away (PendSV,
                          # 0x005FA0C8) adds s16-s31 (64 B, when FP state is live, 0x005FA0D2) and PSPLIM, EXC_RETURN,
                          # r4-r11 (40 B, 0x005FA0DC): 104 + 4 + 64 + 40. (Without FP state: 32 + 4 + 40 = 76 B.)
STOCK_COPY = 0x0046CA15   # the stock copy's entry (Thumb bit set), the hook's tail call
HOOK = "display_copy_hook"
REFRESH_HOOK = "damage_refresh_hook"
ENGINE_FN = "damage_engine_present"
THREAD_FN = "damage_engine_thread"
# The engine thread's stack (C1-R1 item 6): DMG_ENG_STACK in the source, less the top's round-down —
# prvInitialiseNewTask FUN_00454938 takes the top as (stack + depth*4 - 4) & ~7 (0x00454954..0x0045495E,
# V, read for C1 F2b), so with the stack started 8-aligned (damage_engine_start) its top sits 8 B below
# its end
THREAD_STACK_DEFINE = re.compile(r"^#define\s+DMG_ENG_STACK\s+(\d+)u", re.M)
THREAD_TOP_ROUND = 8

def sha(b): return hashlib.sha256(b).hexdigest()

def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

class Report:
    def __init__(self): self.fails, self.passes = [], 0
    def check(self, label, ok, detail=""):
        print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"\n          {detail}" if detail and not ok else ""))
        if ok: self.passes += 1
        else: self.fails.append(label)
    def note(self, text): print(f"  note  {text}")

def main(argv):
    args = list(argv)
    def opt(name, default):
        if name in args:
            i = args.index(name); v = args[i + 1]; del args[i:i + 2]; return v
        return default
    stock_path = pathlib.Path(opt("--stock", str(DEFAULT_STOCK)))
    audit_path = pathlib.Path(opt("--audit", str(DEFAULT_AUDIT)))
    corpus_path = pathlib.Path(opt("--corpus", str(DEFAULT_CORPUS)))
    installed_ref = opt("--installed", DEFAULT_INSTALLED)
    regen = "--no-regen" not in args
    r = Report()

    sys.path.insert(0, str(PATCHES))
    apply_mod = load_module("apply_patches", PATCHES / "apply_patches.py")
    pc = load_module("patch_compress", PATCHES / "patch_compress.py")
    spec = json.loads(PATCH_JSON.read_text())

    print("== 1. stock base ==")
    if not stock_path.exists():
        print(f"  FAIL  stock image not found at {stock_path} (run ./build_cfw.sh --skip-venv, or pass --stock)")
        return 1
    stock = stock_path.read_bytes()
    r.check("stock image == the patch set's pinned base", sha(stock) == spec["base_sha256"],
            f"got {sha(stock)}, want {spec['base_sha256']}")

    print("== 2. committed patch set ==")
    out = apply_mod.apply_ops(stock, spec["patches"])
    r.check("applied output == the pinned output hash", sha(out) == spec["output_sha256"],
            f"got {sha(out)}, want {spec['output_sha256']}")
    m = re.search(r'^OUT_SHA256="([0-9a-f]{64})"', BUILD_SH.read_text(), re.M)
    r.check("build_cfw.sh pins the same output hash", bool(m) and m.group(1) == spec["output_sha256"],
            f"build_cfw.sh has {m.group(1) if m else 'no OUT_SHA256'}")

    print("== 3. reproducibility with the local clang ==")
    if not regen:
        r.note("skipped (--no-regen)")
    else:
        ver = subprocess.run(["clang", "--version"], capture_output=True, text=True).stdout.splitlines()
        r.note(f"clang: {ver[0] if ver else 'not found'}")
        with tempfile.TemporaryDirectory() as td:
            tmp_json = pathlib.Path(td) / "regen.json"
            g = subprocess.run([sys.executable, str(PATCHES / "gen_patches.py"), str(stock_path), str(tmp_json)],
                               capture_output=True, text=True)
            if g.returncode != 0:
                r.check("gen_patches.py ran", False, (g.stderr or g.stdout).strip()[-400:])
            else:
                regen_spec = json.loads(tmp_json.read_text())
                same = regen_spec["patches"] == spec["patches"] and regen_spec["output_sha256"] == spec["output_sha256"]
                diff = sum(1 for a, b in zip(regen_spec["patches"], spec["patches"]) if a != b)
                r.check("the local clang regenerates the committed patch set exactly", same,
                        f"{diff} entr{'y' if diff == 1 else 'ies'} differ; regenerated output {regen_spec['output_sha256'][:16]}… "
                        f"vs committed {spec['output_sha256'][:16]}… — a different clang, or sources changed without "
                        "./build_cfw.sh --update-patches")

    print("== 4. Thumb-bit audit of the appended block ==")
    idx, comp_off, old_ps = pc.find_mainapp(stock)
    app_start = comp_off + 128
    code_lo, code_hi = app_start + pc.APP_PREAMBLE, app_start + old_ps     # the main app's code past its preamble
    # Steps 4 and 6 to 8 read the build's own code: the sources compiled again with build.py's flags into a
    # temporary directory (never the fork's obj/), with -fstack-usage, which writes a .su beside the object and
    # changes no code — checked by comparing the blob with the committed block. Step 4's second reader (C4 FXa) reads
    # its branches; step 6 names the function each branch site lands on from it (C1-R2 A-N3).
    tdo = tempfile.TemporaryDirectory()
    td = pathlib.Path(tdo.name)
    built = None
    try:
        built = compile_for_checks(td, spec, r, pc, old_ps)
    except Exception as exc:                  # report, never mask
        r.check("the sources compiled for steps 4 and 6 to 8", False, f"{type(exc).__name__}: {exc}")
    append_ops = [p for p in spec["patches"] if p["old"] == ""]
    openCFW = None
    if len(append_ops) != 1:
        r.check("exactly one append entry", False, f"found {len(append_ops)}")
    elif not audit_path.exists():
        r.check("audit script present", False, f"not found at {audit_path} (pass --audit)")
    else:
        base = pc.mram_addr(old_ps)
        blob = bytes.fromhex(append_ops[0]["new"])
        with tempfile.TemporaryDirectory() as ad:          # not `td`: that names the built object's directory (steps 4-8)
            bp = pathlib.Path(ad) / "blob.bin"
            bp.write_bytes(blob)
            a = subprocess.run([sys.executable, str(audit_path), str(bp), "--base", hex(base)],
                               capture_output=True, text=True)
        lines = [l for l in a.stdout.splitlines() if l.strip()]
        bad = [l for l in lines if "-> ARM" in l or "MISSING" in l.upper()]
        total = sum(1 for l in lines if l.rstrip().endswith("Thumb"))
        r.check(f"{len(blob):,}-byte block at 0x{base:08x}: {total} constant interworking branches, all Thumb",
                a.returncode == 0 and not bad and total > 0, "\n          ".join(bad) or a.stderr.strip())
        openCFW = total
    # C4 FXa (decisions D18, D33): the second reader, on the built object — every form the first cannot see
    lo, hi = code_lo + pc.DELTA, code_hi + pc.DELTA
    if built is None:
        r.check("every constant target of a bx/blx through a register is Thumb and in the stock code (C4 FXa)", False,
                "the sources were not compiled: no object to read")
    else:
        word = lambda o, b=built["blob"]: int.from_bytes(b[o:o + 4], "little") if 0 <= o <= len(b) - 4 else None
        rows = thumb_targets(parse_dis(built["dis"]), word, built["base"])
        hits, bad = thumb_audit(rows, lo, hi)
        n = {f: sum(1 for x in rows if x[4] and x[5] == f) for f in THUMB_FORMS}
        tg = {}
        for x in hits: tg[x[4]] = tg.get(x[4], 0) + 1
        for k in range(0, len(tg), 6):
            print("      " + "  ".join(f"0x{t:08x}×{c}" for t, c in sorted(tg.items())[k:k + 6]))
        r.check(f"every bx/blx through a register whose register holds a constant on some path (read along every path; "
                f"{sum(1 for x in rows if x[4])} of {len(rows)} such branches, {len(tg)} targets, listed above: "
                + ", ".join(f"{n[f]} {f}" for f in THUMB_FORMS) +
                f"; openCFW's reader counted {openCFW if openCFW is not None else 'none'} adjacent) has bit 0 set and lands in "
                f"the stock main app's code 0x{lo:08x}..0x{hi:08x} ({sum(1 for x in rows if not x[4])} through a register "
                f"with no constant on any path: function pointers, not this check's; C4 FXa)",
                bool(hits) and not bad, "\n          ".join(bad) or "no constant branch target found: nothing was read")

    print("== 5. the main app fits below the OTA flag; the header's checksums and sizes, recomputed ==")
    try:
        fl = load_module("g2flash_mod", FLASHER)
        segs = fl.validate_firmware(out)
        fl.check_mainapp_fits_mram(out, segs)
        s = next(x for x in segs if x["fn"] == fl.REQUIRED_SEGMENT)
        end = fl.APP_LOAD_ADDR + s["ps"] - fl.APP_PREAMBLE
        r.check(f"preamble length matches the payload ({s['ps']:,} B); ends 0x{end:08x}, "
                f"{(fl.OTA_FLAG_ADDR - end) // 1024} KB below the OTA flag", True)
    except Exception as exc:                 # report, never mask
        r.check("check_mainapp_fits_mram", False, str(exc))
    # The C2 flash review's gap A4 (a): every checksum and size the header stores, recomputed by this file's own code,
    # proven first on the stock image (Even's values) — the preamble CRC-32 among them, which the flasher does not check
    for label, ok, detail in header_check(stock, out):
        r.check(label, ok, detail)

    print("== 6. changed sites, against the installed build's ==")
    # the built object compiled at step 4 (the committed block's code): step 6 names the function each branch site lands on
    blob_syms = None if built is None else sorted((built["base"] + off, size, name) for name, off, size in built["funcs"])
    branch_sites, off_entry = 0, []
    funcs = []
    if corpus_path.exists():
        for line in corpus_path.open():
            j = json.loads(line)
            for lo, hi in j["ranges"]:
                funcs.append((int(lo, 16), int(hi, 16), j["name"]))
        funcs.sort()
    def owner(addr):
        for lo, hi, name in funcs:            # small list; linear is fine offline
            if lo <= addr <= hi: return name
        return "-"
    # The C2 flash review's gap A4 (b): every patch is classed by its file offset against the stock container and listed
    # in file order; its description decides nothing (it once did: "crc" or "preamble" in it, or any offset outside the
    # code, printed "metadata" and no check failed)
    classes, outside, stale_fields = classify_patches(spec["patches"], stock)
    def code_sites(patches):
        return {p["offset"]: p for cls, p in classify_patches(patches, stock)[0] if cls == "code"}
    inst = subprocess.run(["git", "-C", str(ROOT), "show", f"{installed_ref}:patches/cfw_patches.json"],
                          capture_output=True, text=True)
    inst_sites = None
    if inst.returncode != 0:
        r.check(f"the installed build's patch set at {installed_ref}", False, inst.stderr.strip())
    else:
        inst_spec = json.loads(inst.stdout)
        r.note(f"installed build: {installed_ref}, pin {inst_spec['output_sha256'][:16]}…")
        if inst_spec["base_sha256"] != spec["base_sha256"]:
            r.check("the installed build has the same stock base", False, "different base images: the sites cannot be compared")
        else:
            inst_sites = code_sites(inst_spec["patches"])
    cand_sites = code_sites(spec["patches"])
    new_sites, changed, named_bad, kind_bad, nb_bad, nb_named = [], 0, [], [], [], []
    for cls, p in classes:
        off = p["offset"]
        if cls == "append":
            print(f"    append   @file 0x{off:07x}  {len(p['new']) // 2:,} B  {p['desc']}")
        elif cls == "header":
            print(f"    header   @file 0x{off:07x}  {p['desc']}")
        elif cls == "OUTSIDE":
            print(f"    OUTSIDE  @file 0x{off:07x}  {max(len(p['old']), len(p['new'])) // 2:,} B in {region(stock, off)}  "
                  f"{p['desc']}")
        else:
            run = off + pc.DELTA
            tag = "?"
            if inst_sites is not None:
                q = inst_sites.get(off)
                if q is None or len(q["old"]) != len(p["old"]):
                    tag = "NEW"; new_sites.append(f"0x{run:08x} {p['desc']}")
                elif q["new"] != p["new"]:
                    tag = "bytes"; changed += 1
                else:
                    tag = "same"
            print(f"    code {tag:5s} @run  0x{run:08x}  in {owner(run):14s} {p['desc']}")
            br = thumb_branch(bytes.fromhex(p["new"]), run)
            if br is not None:
                branch_sites += 1
                land = symbol_at(blob_syms, br[1])
                if land is None:
                    where = (f"outside the built block (stock {owner(br[1])})" if blob_syms is not None
                             else "the built object was not compiled")
                else:
                    where = land[0] + (f"+0x{land[1]:x}" if land[1] else "")
                print(f"               {br[0]} -> 0x{br[1]:08x} {where}")
                if land is None or land[1] != 0:
                    off_entry.append(f"0x{run:08x} {br[0]} -> 0x{br[1]:08x} {where}")
                # C1-R5 A-N6: the symbol it lands on is the one its description names
                want = desc_target(p["desc"])
                if want is None:
                    named_bad.append(f"0x{run:08x} {br[0]}: its description names no target ({p['desc']!r})")
                elif land is not None and blob_syms is not None and (want != (br[0], land[0])):
                    named_bad.append(f"0x{run:08x} {br[0]} lands on {land[0]}, its description names {want[0]} {want[1]}")
            # C1-R5 A-N6: against the installed build's same site — a direct call or branch stays one, of the same
            # kind, and its description names the same target
            q = inst_sites.get(off) if inst_sites is not None and off in cand_sites else None
            if q is not None and len(q["old"]) == len(p["old"]):
                ib = thumb_branch(bytes.fromhex(q["new"]), run)
                # C1-R6 note 5d: a site that is a BL or B.W on both builds is judged by the checks above; any other site
                # writes the installed build's bytes, unless it is named with its reason in NAMED_BYTE_CHANGES
                if q["new"] != p["new"] and (br is None or ib is None):
                    (nb_named if run in NAMED_BYTE_CHANGES else nb_bad).append(f"0x{run:08x} {p['desc']}")
                if ib is not None:
                    if br is None or br[0] != ib[0]:
                        kind_bad.append(f"0x{run:08x}: a {ib[0]} on the installed build, "
                                        + ("not a BL or B.W here (a BLX, a conditional branch or other bytes)" if br is None
                                           else f"a {br[0]} here"))
                    elif desc_target(q["desc"]) != desc_target(p["desc"]):
                        kind_bad.append(f"0x{run:08x}: the installed build's description names "
                                        f"{desc_target(q['desc'])}, this one's {desc_target(p['desc'])}")
    # C2 flash review A4 (b): a patch outside the main app's code (code_lo..code_hi, step 4) is the append or a field named
    # with its reason
    count = {c: sum(1 for k, _ in classes if k == c) for c in ("code", "header", "append")}
    r.check(f"every patch outside the main app's code (file 0x{code_lo:07x}..0x{code_hi:07x}, run 0x{code_lo + pc.DELTA:08x}"
            f"..0x{code_hi + pc.DELTA:08x}) is the append at its payload's end or one of the header fields named with its "
            f"reason in NAMED_OUTSIDE_CODE, at its offset and width, each written once ({len(classes)} patches by file "
            f"offset: {count['code']} code, {count['header']} header, {count['append']} append; the description decides "
            f"nothing; C2 flash review A4 (b))", not outside and not stale_fields,
            ("outside the code and not named: " + "; ".join(
                f"@file 0x{p['offset']:07x} {max(len(p['old']), len(p['new'])) // 2} B in {region(stock, p['offset'])} "
                f"({p['desc']})" for p in outside) + " — a person reads it, and names it with its reason or removes it"
             if outside else "") + (" named but not written exactly once: " + ", ".join(stale_fields) if stale_fields else ""))
    if not funcs: r.note(f"decompile corpus not found at {corpus_path}: function names omitted")
    if inst_sites is not None:
        gone = [f"0x{o + pc.DELTA:08x}" for o in inst_sites if o not in cand_sites]
        if gone: r.note(f"{len(gone)} installed site(s) not in this build: {', '.join(gone)}")
        # C2 F2 (C2-decisions B.8): a new site passes only when it is named, with its reason, in NAMED_NEW_SITES
        # C4 FXa: the record is the installed ref's (an unknown ref has none, so every new site FAILS)
        named_new = NAMED_NEW_SITES.get(installed_ref, {})
        unnamed, stale_new = new_site_problems([int(x.split()[0], 16) for x in new_sites], named_new)
        for x in new_sites:
            if int(x.split()[0], 16) in named_new: r.note(f"new site named in NAMED_NEW_SITES[{installed_ref!r}]: {x} — {named_new[int(x.split()[0], 16)]}")
        r.check(f"no code site the installed build lacks other than those named with their reason in "
                f"NAMED_NEW_SITES[{installed_ref!r}] "
                f"({len(cand_sites)} sites: {len(cand_sites) - len(new_sites) - changed} same, {changed} with changed bytes, "
                f"{len(new_sites)} new, {len(new_sites) - len(unnamed)} of them named; C2-decisions B.8)", not unnamed and not stale_new,
                ("new and not named: " + "; ".join(x for x in new_sites if int(x.split()[0], 16) in unnamed) +
                 " — review each against FORK.md §3.1 (no new site on a boot-time path) before anything else" if unnamed else "") +
                (" named but not a new site here: " + ", ".join(f"0x{a:08x}" for a in stale_new) if stale_new else ""))
    # C1-R2 A-N3: the symbol each branch site lands on is printed above; a site whose branch lands anywhere but
    # on a function's entry in the built block is a redirect the site list cannot show as "moved with the layout"
    r.check(f"every code site that is a BL or B.W lands on a function's entry in the built block ({branch_sites} "
            f"branch sites, each printed with its symbol)", blob_syms is not None and not off_entry,
            "; ".join(off_entry) or "the built object was not compiled: no symbols")
    r.check(f"every branch site lands on the function its description names ({branch_sites} sites; C1-R5 A-N6)",
            blob_syms is not None and branch_sites > 0 and not named_bad,
            "; ".join(named_bad) or "the built object was not compiled: no symbols")
    if inst_sites is not None:
        r.check("every code site that is a direct call or branch on the installed build is one here, of the same kind, "
                "its description naming the same target (C1-R5 A-N6)", not kind_bad, "; ".join(kind_bad) +
                " — a person reviews the change against FORK.md §3.1")
        if nb_named: r.note("named in NAMED_BYTE_CHANGES: " + "; ".join(f"{x} ({NAMED_BYTE_CHANGES[int(x.split()[0], 16)]})" for x in nb_named))
        stale = [f"0x{a:08x}" for a in NAMED_BYTE_CHANGES if not any(x.startswith(f"0x{a:08x}") for x in nb_named)]
        r.check(f"every code site that is not a direct call or branch has the installed build's bytes, or is named with its "
                f"reason in NAMED_BYTE_CHANGES ({len(nb_named)} named; C1-R6 note 5d)", not nb_bad and not stale,
                ("changed: " + "; ".join(nb_bad) + " — a person reviews it against FORK.md §3.1 and names it in "
                 "verify.py with its reason" if nb_bad else "") + (" named but not changed: " + ", ".join(stale) if stale else ""))
    # C2 F2 (§6.2: the hook never consumes): every exit of the input hook is the stock dispatcher's tail call with the
    # record and its length as they came in, read in the built object as the copy hook's stock path is (step 7)
    if built is not None:
        probs, tails = input_hook_exits(parse_dis(built["dis"]))
        r.check(f"every exit of {INPUT_HOOK} is a tail call to the stock input dispatcher 0x{INPUT_DISPATCH:08x}, the frame "
                f"released and r0, r1 the entry's on every path ({tails} found; Damage FIRMWARE.md §6.2: it never consumes)",
                not probs, "; ".join(probs))

    if built is not None:
        # the stock main app's code, for step 7's walk of the stock code Damage calls: file offsets
        # [the payload past its preamble, the payload's end), run address = offset + DELTA
        built["stock"] = (stock, app_start + pc.APP_PREAMBLE, app_start + old_ps, pc.DELTA, td)
        print("== 7. the display task's stack, and the engine thread's ==")
        stack_check(built, r)
        print("== 8. the masked section ==")
        built["unread_args"] = UNREAD_ARGS
        built["word_args"] = WORD_ARGS_READ
        built["stores_read"] = STORES_READ                # C3 F5: the stores read by hand (the selftest's objects carry none)
        masked_check(built, r)
    tdo.cleanup()

    print()
    if r.fails:
        print(f"RESULT: {len(r.fails)} of {len(r.fails) + r.passes} check(s) failed — do not flash.")
        return 1
    print(f"RESULT: all {r.passes} checks passed. This does NOT authorise flashing (DAMAGE.md).")
    return 0

# ---- steps 7 and 8 -------------------------------------------------------------------------------

def objdump_tool():
    import shutil
    for t in LLVM_OBJDUMP:
        w = shutil.which(t) or (t if os.path.isabs(t) and os.access(t, os.X_OK) else None)
        if w: return w
    raise RuntimeError(f"llvm-objdump not found (looked for {', '.join(LLVM_OBJDUMP)})")

def compile_for_checks(td, spec, r, pcm, old_ps):
    """Compile patches_main.c as gen_patches.py does (build.py's flags and blob layout) plus -fstack-usage,
    into td. Returns {obj, su, funcs, base, dis} or None."""
    build = load_module("build_for_verify", PATCHES / "build.py")
    build.OBJ_DIR = str(td)
    blob, funcs, _ = build.compile_text(str(PATCHES / "patches_main.c"), extra=("-fstack-usage",))
    obj, su = td / "patches_main.o", td / "patches_main.su"
    append = [p for p in spec["patches"] if p["old"] == ""]
    blob_off = pcm.align_up(old_ps, pcm.BLOB_ALIGN)
    base = pcm.mram_addr(blob_off)
    committed = bytes.fromhex(append[0]["new"])[blob_off - old_ps:] if len(append) == 1 else b""
    r.check(f"steps 4 and 6-8 read the committed block's code (the compile with -fstack-usage gives the same "
            f"{len(blob):,} B; run base 0x{base:08x})", committed == blob,
            "the sources and the committed patch set differ (run ./build_cfw.sh --update-patches), or "
            "-fstack-usage changed the code: steps 4 and 6 to 8 describe the sources, not the image")
    if not su.exists():
        r.check("-fstack-usage wrote its report", False, f"no {su.name}"); return None
    # C1-R6 A6-2 (b): with relocations (-r). A call to a global function is a relocation in the object, its field
    # showing `bl <self+off>`; parse_dis takes the target from the relocation, so every call graph below sees it.
    dis = subprocess.run([objdump_tool(), "-dr", "--no-show-raw-insn", str(obj)], capture_output=True, text=True)
    if dis.returncode != 0:
        r.check("llvm-objdump ran", False, dis.stderr.strip()[-300:]); return None
    return {"obj": obj, "su": su.read_text(), "funcs": funcs, "base": base, "dis": dis.stdout, "blob": blob,
            "busy": probe_field(td, build, BUSY_FIELD, r),
            "c2_fields": {k: probe_field(td, build, k, r) for k in C2_RELEASE_FIELDS}}

# C2 F2: the two fields a release point clears inside the masked section beside the word (§6.3, §6.8)
C2_RELEASE_FIELDS = ("bind_live", "bind_seq")

# C1-R2 A-N2: the engine's busy word, by its offset in the context as the build's own compiler lays it out
BUSY_FIELD = "eng_busy"

def probe_field(td, build, field, r):
    """(offset, size) of customCfwContext.<field> from a probe compile of cfw_context.h with build.py's
    flags (an -S of two constants read back), or None with a FAIL."""
    src = td / "probe_field.c"
    src.write_text("#include <stddef.h>\n#include \"cfw_context.h\"\n"
                   f"const unsigned dmg_probe_off = offsetof(customCfwContext, {field});\n"
                   f"const unsigned dmg_probe_size = sizeof(((customCfwContext *)0)->{field});\n")
    p = subprocess.run([build.CLANG, *build.CFLAGS, "-I", str(PATCHES), "-S", "-o", "-", str(src)], capture_output=True, text=True)
    got = {k: re.search(rf"^{k}:\s*\n\s*\.long\s+(\d+)", p.stdout, re.M) for k in ("dmg_probe_off", "dmg_probe_size")}
    if p.returncode != 0 or not all(got.values()):
        r.check(f"the probe compile of {field}'s offset", False, (p.stderr or p.stdout).strip()[-300:]); return None
    return int(got["dmg_probe_off"].group(1)), int(got["dmg_probe_size"].group(1))

def thumb_branch(b, pc):
    """("bl" | "b.w", target) of a 4-byte Thumb-2 BL (T1) or B.W (T4) at run address pc, else None (the
    inverse of patch_compress.py's enc_bl / enc_bw)."""
    if len(b) != 4: return None
    hw1, hw2 = b[0] | b[1] << 8, b[2] | b[3] << 8
    if hw1 & 0xF800 != 0xF000: return None
    kind = "bl" if hw2 & 0xD000 == 0xD000 else "b.w" if hw2 & 0xD000 == 0x9000 else None
    if kind is None: return None
    s = (hw1 >> 10) & 1
    i1, i2 = 1 - (((hw2 >> 13) & 1) ^ s), 1 - (((hw2 >> 11) & 1) ^ s)
    off = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    return kind, pc + 4 + (off - (1 << 25) if s else off)

# C1-R5 A-N6: the target a site's description names — "bl NAME …" or "b.w NAME …", as patches/patch_compress.py writes
# them beside each enc_bl / enc_bw. One description predates that form; its target is read here by name (a person read
# patch_compress.py: enc_bw(EVENAI_ENTRY_SITE, evenai_entry_addr), the trampoline faceclaw_evenai_display_entry).
DESC_TARGETS = {"even_ai_display_ctrl entry -> conditional Faceclaw lease trampoline": ("b.w", "faceclaw_evenai_display_entry")}

# C1-R6 note 5d: the code sites that are not a direct call or branch and whose bytes differ from the installed build's,
# each named here by its run address with its reason, after a person has read it against FORK.md §3.1 (a boot-time
# reservation, the connection profile's words, a container bound: a change there changes the stock code's behaviour).
# Empty: the candidate changes none. The next build that needs such a site adds it here, in view.
NAMED_BYTE_CHANGES = {}

# C2 F0b (the lead's ruling on the read's answer 3): step 8's A6-1 check passes a call argument whose value the stack
# reading leaves unread (the source rule is the backstop). Their number on the pinned build, read by hand, with the pin
# it was read at; step 8 FAILS when the build's number differs, so a new one is read before this moves.
# C2 F2: 30 — c1's 29, less three gone from damage_op_motion's tail, plus F1's two (damage_op_motion's calls of
# damage_motion_apply and damage_motion_commit, r3 the stacked fifth argument `rl`) and F2's two (damage_motion_source's
# call of damage_render_scaled, r1 its own stacked fifth argument `c`, the paint's clip, and r2 its sixth, `x`); each
# read by hand, named in DAMAGE.md. C2 F2's last fix round (C2-decisions R.2): held site for site — function, call target (a
# symbol, or a call register's constant), register — as WORD_ARGS_READ is, so one site swapped for another FAILS.
# C3 F5: 92 at the C3 candidate — C2's 30 less one (damage_motion_value's call of damage_motion_seg, now resolved) plus
# 63 call sites under 47 keys the C3 stages added; each read by hand at instruction level (the register followed through
# its stack slot to the source's argument), every one a context base, an instance, track or segment pointer inside
# eng_inst[0..3] or on a stack, a buffer, a pointer to a walk's local, or an integer — never the busy word's address
# (formed only inside the claim, the let-down and damage_engine_decide); the readings are in DAMAGE.md (C3 F5).
# C3 X3 (the fix round after V2F; the label moved to 58741c4a… once the focused read FX re-read every changed entry): still 92,
# one site swapped — display_copy_hook's call of cfw_draw_flags [r1] is now resolved (r1 = the framebuffer pointer loaded
# from 0x200007B8), and its call of the stock data-cache clean FUN_0047510E [r3] is new: r3 holds the context base (ctx,
# reloaded from its stack slot), never ctx + 0xF18, and the callee, handed a descriptor in r0, never reads r3 on that path
# and stores only to the SCB's cache registers and its own stack (read at instruction level, C3-X3F-built.md).
# C4 FXa (the label moved to C4's 64919a51…, the head's set regenerated at code 5b5c8c0, once every changed entry was read):
# 96 — C3's 92, one site out and five in. In (a): damage_glyphs_walk now makes three calls each of damage_glyphs_alphabet
# [r2] and [r3], damage_glyphs_alpha_in [r3] and damage_glyphs_glyph [r3] where C3 made two (C4 F1's walk and ROWS' walk
# inlined; F1 and F2 listed them, C4-F2-built.md §4). Read at instruction level on the head's object, all nine calls (FXa,
# C4-FXa-built.md; the glyph one also by F1, C4-F1-built.md §6): r2 and r3 are loaded (ldr, ldrd) from [sp, #0xa8] and
# [sp, #0xac], past the walk's 168-B frame (push.w of nine registers, sub sp, #0x84): its fifth and sixth incoming
# arguments `lo` and `hi`. No store in the function writes either slot (the stack reading's origins end at the frame's
# sub sp), and its one caller (damage_motion.c:739, in damage_motion_walk_as) passes &lo and &hi, its own locals, which
# the callees fold the read range into — never the busy word's address. In (b): damage_rows_paint's call of
# damage_rows_phase [r2] — r2 = r6 = [sp, #0xe4], the paint's sixth argument `e`, handed down from damage_motion_paint through damage_effects_paint (whose passes of it are
# in the record); damage_rows_phase holds no store (no str*/stm* in its body) and is a leaf (V on the object, read in
# the first general review, FR1-b.md point 2). Out: damage_engine_present's call of damage_engine_note_done [r1] — the
# call stands (one bl, r1 still read, every store still made), but r1 now holds the constants 0..7 or the loop's index
# on every path, so the stack reading resolves it: register allocation, not inlining (C4-F3X-built.md §3 (a), this
# file's Flow run on the C3 and C4 objects).
# AFX-1 (the label moved to anim1's 7c856db8…, the set regenerated at code e7031f7, once every entry was read at instruction
# level on the head's object or shown by tool to stand there; ANIM-AFX1-built.md, its table): 109 under 83 keys — C4's 96, six
# out and nineteen in. Out: damage_engine_present's calls of cfw_draw_flags, damage_engine_decide, damage_engine_note_done and
# damage_motion_paint [r0] (r0 now reads as the context base passed in, ('off', 0): the C4 code's stm through a copy of sp is
# gone) and damage_effects_paint's calls of damage_pieces_old and damage_shrink [r3] (r3 = &in->track[t], computed from r1:
# read as an index, not a stack value). In: AF1's twelve (damage_flow_old's mover_G [r1-r3] and vac_of [r0], damage_pieces_old's
# vac_of [r0] and pieces_D [r2] x4, damage_shrink's vac_of [r0], damage_vac_run's b row_blit [r3], one walk_as name_profile
# [r1]), AF2's two (the second walk_as name_profile [r1], damage_burn's vac_of [r0]), AF2b's two (damage_motion_paint's
# damage_motion_decay [r0] ctx, [r1] buf) and AF1X's three nobody had read (damage_motion_paint's damage_effects_waits [r0]
# ctx from [sp,#0x70], [r1] the instance (r1 at entry, or [sp,#0x50]), [r2] the track index r6). Of the 109, 51 stand by tool
# on the object they were read on (the function's instructions equal, or differing only in movw/movt constants that a forward
# taint shows never reach the register) and 58 were read again on the head's object: every one a caller's stacked argument
# (the mover, b, k, lens, rl_, e), the context, an instance, track or eval pointer, a stack local written once, an
# out-parameter a named callee writes with an integer, a zero-extended byte or halfword, or a leftover the callee never reads
# as a pointer — never the busy word's address (formed only in the claim, the let-down and damage_engine_decide).
# AFX-3 (the image stage's review, ANIM-AFXR.md finding 2): "stands by tool" compares the function that holds the call, not
# its callers, so an entry whose reading ends at a stacked argument — damage_glyphs_walk's lo and hi, damage_rows_paint's e,
# damage_pieces_new's and damage_flow_old's m, b and k, damage_motion_source's c and x — rests on its callers (of which
# damage_motion_walk_as, damage_effects_paint and damage_motion_paint changed): at the next re-read the callers are compared too.
UNREAD_ARGS = (109, "7c856db89c3416d76d9d32b154680b2948e28442db9720cbee7b1eb51e3501b5", (
    'cfw_builtin_draw_string bl cfw_builtin_glyph [r0]',
    'cfw_builtin_draw_string bl cfw_builtin_glyph [r1]',
    'cfw_builtin_draw_string bl cfw_builtin_glyph [r1]',
    'cfw_builtin_draw_string bl cfw_builtin_glyph [r2]',
    'cfw_builtin_draw_string bl cfw_builtin_glyph [r2]',
    'cfw_builtin_draw_string blx 0x004d5665 [r3]',
    'damage_burn bl damage_vac_of [r0]',
    'damage_dispatch_v2 bl damage_cache_write_list [r3]',
    'damage_dispatch_v2 bl damage_refuse [r1]',
    'damage_dispatch_v2 bl present_shadow [r1]',
    'damage_effects_paint bl damage_mover_of [r2]',
    'damage_engine_thread blx 0x0044969d [r3]',
    'damage_flow_old bl damage_mover_G [r1]',
    'damage_flow_old bl damage_mover_G [r2]',
    'damage_flow_old bl damage_mover_G [r3]',
    'damage_flow_old bl damage_vac_of [r0]',
    'damage_glyphs_walk bl damage_glyphs_alpha_in [r3]',
    'damage_glyphs_walk bl damage_glyphs_alpha_in [r3]',
    'damage_glyphs_walk bl damage_glyphs_alpha_in [r3]',
    'damage_glyphs_walk bl damage_glyphs_alphabet [r2]',
    'damage_glyphs_walk bl damage_glyphs_alphabet [r2]',
    'damage_glyphs_walk bl damage_glyphs_alphabet [r2]',
    'damage_glyphs_walk bl damage_glyphs_alphabet [r3]',
    'damage_glyphs_walk bl damage_glyphs_alphabet [r3]',
    'damage_glyphs_walk bl damage_glyphs_alphabet [r3]',
    'damage_glyphs_walk bl damage_glyphs_glyph [r3]',
    'damage_glyphs_walk bl damage_glyphs_glyph [r3]',
    'damage_glyphs_walk bl damage_glyphs_glyph [r3]',
    'damage_motion_fast bl damage_row_blit [r2]',
    'damage_motion_paint bl damage_effects_paint [r0]',
    'damage_motion_paint bl damage_effects_paint [r1]',
    'damage_motion_paint bl damage_effects_paint [r2]',
    'damage_motion_paint bl damage_effects_paint [r3]',
    'damage_motion_paint bl damage_effects_waits [r0]',
    'damage_motion_paint bl damage_effects_waits [r1]',
    'damage_motion_paint bl damage_effects_waits [r2]',
    'damage_motion_paint bl damage_motion_decay [r0]',
    'damage_motion_paint bl damage_motion_decay [r1]',
    'damage_motion_paint bl damage_motion_source [r0]',
    'damage_motion_paint bl damage_motion_source [r0]',
    'damage_motion_paint bl damage_motion_source [r1]',
    'damage_motion_paint bl damage_motion_source [r1]',
    'damage_motion_paint bl damage_motion_source [r2]',
    'damage_motion_paint bl damage_motion_source [r2]',
    'damage_motion_paint bl damage_motion_source [r3]',
    'damage_motion_paint bl damage_motion_source [r3]',
    'damage_motion_paint bl damage_motion_value [r0]',
    'damage_motion_paint bl damage_motion_value [r0]',
    'damage_motion_paint bl damage_motion_value [r1]',
    'damage_motion_paint bl damage_motion_value [r1]',
    'damage_motion_paint bl damage_motion_value [r2]',
    'damage_motion_paint bl damage_motion_value [r2]',
    'damage_motion_source b damage_motion_fast [r3]',
    'damage_motion_source bl damage_render_runs [r1]',
    'damage_motion_source bl damage_render_runs [r2]',
    'damage_motion_source bl damage_render_runs [r3]',
    'damage_motion_source bl damage_render_scaled [r1]',
    'damage_motion_source bl damage_render_scaled [r2]',
    'damage_motion_source bl damage_row_blit [r2]',
    'damage_motion_value bl damage_motion_source_size [r2]',
    'damage_motion_value bl damage_motion_source_size [r3]',
    'damage_motion_walk_as bl damage_motion_name_profile [r1]',
    'damage_motion_walk_as bl damage_motion_name_profile [r1]',
    'damage_op_fill bl damage_read_lens_rect [r1]',
    'damage_op_lut bl damage_read_lens_rect [r1]',
    'damage_op_motion bl damage_budget_ok [r2]',
    'damage_op_motion bl damage_budget_ok [r2]',
    'damage_op_motion bl damage_engine_start [r1]',
    'damage_op_motion bl damage_engine_start [r2]',
    'damage_op_motion bl damage_engine_start [r3]',
    'damage_op_motion bl damage_motion_apply [r3]',
    'damage_op_motion bl damage_motion_closes [r2]',
    'damage_op_motion bl damage_motion_closes [r3]',
    'damage_op_motion bl damage_motion_commit [r3]',
    'damage_op_motion bl present_shadow [r1]',
    'damage_op_save bl damage_read_lens_rect [r1]',
    'damage_pieces_new bl damage_pieces_D [r0]',
    'damage_pieces_new bl damage_pieces_D [r2]',
    'damage_pieces_old bl damage_mover_G [r1]',
    'damage_pieces_old bl damage_mover_G [r2]',
    'damage_pieces_old bl damage_mover_G [r3]',
    'damage_pieces_old bl damage_pieces_D [r0]',
    'damage_pieces_old bl damage_pieces_D [r0]',
    'damage_pieces_old bl damage_pieces_D [r0]',
    'damage_pieces_old bl damage_pieces_D [r0]',
    'damage_pieces_old bl damage_pieces_D [r2]',
    'damage_pieces_old bl damage_pieces_D [r2]',
    'damage_pieces_old bl damage_pieces_D [r2]',
    'damage_pieces_old bl damage_pieces_D [r2]',
    'damage_pieces_old bl damage_vac_of [r0]',
    'damage_refresh_hook blx 0x004ca565 [r2]',
    'damage_refresh_hook blx 0x004ca565 [r3]',
    'damage_rows_paint bl damage_rows_phase [r2]',
    'damage_shrink bl damage_mover_G [r1]',
    'damage_shrink bl damage_mover_G [r2]',
    'damage_shrink bl damage_mover_G [r3]',
    'damage_shrink bl damage_vac_of [r0]',
    'damage_vac_run b damage_row_blit [r3]',
    'damage_zwrite_inflate blx 0x005bea87 [r1]',
    'display_copy_hook bl cfw_draw_flags [r0]',
    'display_copy_hook bl damage_engine_present [r0]',
    'display_copy_hook bl damage_engine_present [r0]',
    'display_copy_hook bl damage_engine_present [r2]',
    'display_copy_hook blx 0x0047510f [r2]',
    'display_copy_hook blx 0x0047510f [r3]',
    'image_dispatch bl cfw_builtin_draw_string [r3]',
    'image_dispatch bl cfw_texture_draw_image [r3]',
    'image_dispatch bl cfw_texture_draw_string [r3]',
    'image_dispatch bl present_shadow [r1]',
))

# C2 F2 (C2-decisions H.2): the calls step 8's A6-1 check FAILS — the busy word's address in an argument register its
# callee may read — whose callee was read at INSTRUCTION level, the register followed until it is overwritten through
# every call it is handed on to, and found never to be stored through. Each is "function, the call (its target: a symbol,
# or a call register's constant), [the register]"; the reading is in DAMAGE.md. Step 8 FAILS when the build's set differs
# (a new site is read by hand, or made a source change, before this moves; one that no longer occurs is taken out).
# C3 F5: + 2 — damage_container_destroy's calls of damage_motion_send_ui and of the gate's give FUN_0047386A with the
# word's address left in r1 by the inlined let-down: damage_motion_send_ui writes r1 (`movs r1, #0`, after its context
# test) before any read, and with no context returns without reading it; FUN_0047386A pushes r2/r3 (not r1), calls the
# in-interrupt test FUN_00442228 (reads IPSR only) and writes r1 on every path before its next call (0x0047387E,
# 0x00473890, 0x0047389E).
# C3 X3 (V2F E-2's line changed the destroy's code; the label moved with FX's re-read): - 2 — damage_container_destroy's two
# calls no longer receive the word's address: the let-down now holds it in r0, which is overwritten (0 or 1, then ctx)
# before the gate's give and the send; reached from the let-down, r1 holds the word's VALUE (ldrexb) and r2 0, and no path
# leaves the word's address in r1-r3 there (read at instruction level, C3-X3F-built.md; step 8's reading names no key).
# C4 FXa (the label moved to C4's 64919a51…): + 1 — present_shadow's call of the stock master-role test 0x0045A569 (blx r0
# at 0x007A065E) with r2 holding the word's address. The callee at instruction level (research/fwread.py dis 0x45a568):
# `ldr.w r0, [pc, #0xb88]; ldrb r0, [r0]; bx lr` — it reads one byte, never r2, and stores nothing (V: C4-F3-built.md
# step 8, read again in the first general review, FR1-b.md point 1). damage_engine_present's flush call stands as C3 read it.
# AFX-3 (the label moved to anim1's 7c856db8…; both read again on the candidate image, whose bytes of the two callees are
# stock's; ANIM-AFX3-built.md): the same two. damage_engine_present's blx r1 at 0x00795894 (r1 = 0x0047510F; r3 may hold
# ctx + 0xF24, the word): FUN_0047510E, handed the descriptor at sp+0x80 in r0, takes its by-address path (0x00475168 on), which
# never reads r3; its other path (r0 = 0) writes r3 at 0x0047513A before it reads it at 0x0047514E; its stores besides the push
# go through r1, r4 and r0 loaded from literals (0xE000ED84, 0xE000EF6C, 0xE000EF68: 0x0047512C, 0x0047514C, 0x0047517C).
# present_shadow's blx r0 at 0x007A065E (r0 = 0x0045A569; r2 may hold the word's address): 0x0045A568 is `ldr.w r0,
# [0x0045B0F4]; ldrb r0, [r0]; bx lr` — it reads no r2 and stores nothing.
WORD_ARGS_READ = (2, "7c856db89c3416d76d9d32b154680b2948e28442db9720cbee7b1eb51e3501b5",
                  ("damage_engine_present blx 0x0047510f [r3]", "present_shadow blx 0x0045a569 [r2]"))

# C3 F5: the stores of the word's width (1 B) at offset 0 that step 8's reading cannot place (the register they go through
# comes off a stack slot or a computed base), each read by hand at instruction level and found not to be the word —
# "function mnemonic operands" (DAMAGE.md, C3 F5): damage_engine_present's deferred empty of a PLAY-AFTER's recorded owner
# (r0 = r9 + slot·0x294, eng_inst[after] with after below 4 tested first: its state byte); damage_refresh_hook's
# eng_owed_mask (r2 = ctx + 0x185C, spilled at 0x7C06 as r8 = r9 + 0x185C); damage_motion_seg's first store (r12 = its
# stacked fifth argument, a damage_seg: a caller's local, an eval's on a stack, or ctx->eng_eval.g at ctx + 0x2754).
# C4 FXa: C4's head (the set regenerated at 5b5c8c0) leaves the same three unplaced (this check passed there in F3X's and
# the first general review's runs); they were not read again by hand at C4, so the label stays at C3's pin.
# AFX-3 (the label moved to anim1's 7c856db8…; the three read again on the candidate image, each register followed back on
# every path: ANIM-AFX3-built.md). The word is at ctx + 0xF24 now, and two bases are others than C3's text above:
# 0x00795126 `strbeq r2, [r0]`: r0 = r10 + after·r9 (the smlabb at 0x007950F8), r10 = ctx + 0x4D4 and r9 = 0x294 on every path
# (restored at 0x007954DE and 0x007954EA), after below 4 tested at 0x007950EC-EE: eng_inst[after]'s state byte, at most
# ctx + 0xC90. 0x0079C398 `strb r1, [r2]`: r2 = [sp,#0x10], stored once (0x0079C02A) as r8 = ctx + 0x1868 (0x0079BFAA):
# eng_owed_mask. 0x007AA430 `strb.w r6, [r12]`: r12 = damage_motion_seg's stacked fifth argument, over its nine callers:
# sp + a constant on every path in seven (0x007A796A, 0x007A865C, 0x007A8AB8, 0x007A8CAA, 0x007A8EAC, 0x007ABA90, 0x007ACC08);
# damage_motion_value's e->g (0x007AC6F2, offset 0 of its stacked seventh argument), over its four callers a stack eval
# (0x007A7710, 0x007ABB3A) or ctx + 0x26C0, the context's eng_eval (0x007AE02E, 0x007AE322); damage_mover_of's m->g
# (0x007ACCFA, offset 0 of its r3), over its three callers a stack mover (0x007A988E, 0x007ACA2E, 0x007AF150).
STORES_READ = (3, "7c856db89c3416d76d9d32b154680b2948e28442db9720cbee7b1eb51e3501b5",
               ("damage_engine_present strbeq r2, [r0]",
                "damage_motion_seg strb.w r6, [r12]",
                "damage_refresh_hook strb r1, [r2]"))

# C2 F2 (C2-decisions B.8; FORK.md §3.1): the code sites the installed build lacks that a person has reviewed and
# accepted, by run address, with the reason. Any other new site FAILS step 6, and so does a name here the build lacks.
# C3 F0: empty. C2's one new site (0x00443FB0, `bl damage_input_hook`, the ui_task event loop's only call to the stock
# input dispatcher FUN_00442D86; accepted 2026-11-17) is on the installed build since C2 was flashed (2026-11-19), so it
# is no longer new; C3 adds no site (Damage FIRMWARE.md §7: "No new patch site"). The next build that needs one names
# it here, in view.
# C4 FXa: keyed by the installed ref (`--installed`), so moving the default moves the record with it. "c3" (the default,
# installed 2026-11-20): empty — C4's head has 27 code sites against C3's, 11 the same, 16 with changed bytes, 0 new, and
# every direct call on C3 is one here to the same named function; no site on a boot-time path (FORK.md §3.1; reviewed
# site by site in the first general review, FR1-b.md point 3 and "The sites"). "c2" keeps C3's record, so the comparison
# with C2 stays reachable: there the destroy site is new and named.
C3_DESTROY_SITE = {0x00493DAC: "bl damage_container_destroy: evenhub_container_list_destroy FUN_00493D02's call of "
                               "common_image_destroy FUN_004DCA3C, the only way to stock's one free of buffer A (Damage "
                               "FIRMWARE.md §7.1, §7.3; C3-F2-facts.md), C3's one new site -- it runs only when an EvenHub "
                               "page is rebuilt or left, not a boot-time path (FORK.md §3.1); accepted 2026-11-19 "
                               "(C3-decisions I)"}
NAMED_NEW_SITES = {"c3": {}, "c2": C3_DESTROY_SITE}
C2_INPUT_SITE = {0x00443FB0: "bl damage_input_hook (C2's site, the self-test's example)"}

# C2 F2: the input hook (Damage FIRMWARE.md §6.2: it never consumes) and the ui_task it runs on (§5.2's table)
INPUT_HOOK = "damage_input_hook"
INPUT_DISPATCH = 0x00442D87   # FUN_00442D86, the stock input dispatcher, Thumb bit set: the hook's every exit
UI_TASK_STACK = 0xC000        # V: the ui_task FUN_004437E0's stack, attr 0x0075378C, created at 0x00444842 (§5.2)
UI_TASK_FRAME = 40            # V: its frame at the dispatcher's call, `push.w {r1-r9, lr}` at 0x004437E0 (read with
                              # research/fwread.py dis); I: no sp move between it and 0x00443FB0 (not walked)
# C3 X2 (C3-decisions U, carried item 2): the one new site's function on the ui_task, walked as the input hook is. Every
# call of evenhub_container_list_destroy FUN_00493D02 (the site's function) lies under one stock function, the EvenHub
# event handler at 0x004E1490 (its address held only in the record at 0x006A4528: it is reached through a register).
# Read with research/fwread.py dis/calls/refs (2026-11-20), each frame at its call — push (and sub sp) at the entry, no
# other sp move before the call: 0x004E1490 56 B (push.w 7 regs, sub sp #0x1c) at 0x004E16EC -> 0x00496544 80 B (push.w 7
# regs, sub sp #0x34; the shutdown and timeout-page handler, its own calls at 0x00496BA6/0x00496D2E) at 0x00496BB2 ->
# 0x004955B4 3,480 B (push.w 7 regs, sub.w sp #0xd00, sub sp #0x7c; the page create) at 0x0049575E -> FUN_00493AB6 24 B
# (push 6 regs) at 0x00493B0E -> FUN_00493D02 32 B (push 8 regs) at the site 0x00493DAC: 3,672 B, the deepest of its
# paths (0x004E1490 -> FUN_00493D02 directly 88; -> 0x00496544 -> it 168; -> 0x00494BEC 3,480 -> 0x00493BDC 24 -> it
# 3,592). V for those frames. NOT counted (I, not read): the ui_task's frames above 0x004E1490 — whatever calls it
# through the register; the check below prints the room the ui_task's stack leaves them.
DESTROY_FN = "damage_container_destroy"
DESTROY_SITE_FRAME = 3672
UI_TASK_ROOTS = ((INPUT_HOOK, UI_TASK_FRAME, "its frame at the site"),
                 (DESTROY_FN, DESTROY_SITE_FRAME, "the stock frames from the EvenHub event handler 0x004E1490 to the site "
                                                  "(the frames above that handler, reached through a register, not read)"))

def new_site_problems(new_runs, named):
    """C2 F2: (the new code sites not named in `named`, the names `named` holds that are not new sites) — run addresses."""
    return sorted(a for a in new_runs if a not in named), sorted(a for a in named if a not in new_runs)

# ---- step 5's header and step 6's classes (the C2 flash review, reader A's finding A4) -------------------------------
# The EVENOTA container as the stock image lays it out (build072 flash-review-C2-A.md §1, read with the reader's own
# code): a 0x40-byte header (the component count at +8); a 16-byte TOC entry per component at 0x40 + 16 i (id, the
# subheader's file offset, size = payload size + 128, the payload's CRC-32C); a 128-byte subheader there (the payload
# size ps at +8, the CRC-32C again at +12, the name at +48); then the payload. The main app's payload opens with a
# 32-byte preamble: [0] the length the boot program programs in its low 24 bits (top byte 0x04, which the reader reads
# as bit 26, the boot program's CRC test), [4] a CRC-32 (zlib's) over payload[8:ps], [0x14] the load address.
# g2flash.py checks the CRC-32Cs, the length against ps and the load address; the preamble CRC-32 is tested only by the
# boot program at the next start, after the whole transfer.
MAINAPP = "ota/s200_firmware_ota.bin"
PREAMBLE = 0x20

def container(img):
    """The components of an EVENOTA image: dicts of i, name, toc (its TOC entry's file offset), off (its subheader's),
    size and crc (the TOC's), ps and sub_crc (the subheader's)."""
    out = []
    for i in range(struct.unpack_from("<I", img, 8)[0]):
        toc = 0x40 + 16 * i
        _eid, off, size, crc = struct.unpack_from("<IIII", img, toc)
        ps, sub_crc = struct.unpack_from("<II", img, off + 8)
        out.append(dict(i=i, name=bytes(img[off + 48:off + 128]).split(b"\0")[0].decode("latin1"), toc=toc, off=off,
                        size=size, crc=crc, ps=ps, sub_crc=sub_crc))
    return out

def mainapp(comps):
    """The one main-app component; raises ValueError for none or two."""
    m = [c for c in comps if c["name"] == MAINAPP]
    if len(m) != 1: raise ValueError(f"{len(m)} components named {MAINAPP}")
    return m[0]

_CRC32C = []
def crc32c(buf):
    """CRC-32C as the container stores it: the polynomial 0x1EDC6F41 fed most significant bit first, register 0, no
    final xor (not the reflected iSCSI form). Written here apart from the build's and the flasher's; step 5 proves it on
    the stock image's six components before it judges the output."""
    if not _CRC32C:
        for b in range(256):
            c = b << 24
            for _ in range(8): c = ((c << 1) ^ 0x1EDC6F41) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
            _CRC32C.append(c)
    c = 0
    for x in buf: c = ((c << 8) & 0xFFFFFFFF) ^ _CRC32C[(c >> 24) ^ x]
    return c

def header_rows(img, c32c=crc32c):
    """Every checksum and size the header stores beside the value recomputed here: (kind, label, file offset, stored,
    recomputed) with kind "crc32c" (each component's TOC and subheader CRC-32C), "pre_crc" (the main app's preamble
    CRC-32) or "size" (each TOC size against ps + 128, each payload's end inside the file, the main app's at its end)."""
    rows, comps = [], container(img)
    m = mainapp(comps)
    for c in comps:
        tag, end = f"[{c['i']}] {c['name']}", c["off"] + 128 + c["ps"]
        rows.append(("size", f"{tag} TOC size (ps + 128)", c["toc"] + 8, c["size"], c["ps"] + 128))
        if end > len(img):
            rows.append(("size", f"{tag} payload end inside the file", c["off"] + 8, end, len(img)))
            continue
        crc = c32c(bytes(img[c["off"] + 128:end]))
        rows.append(("crc32c", f"{tag} TOC CRC-32C", c["toc"] + 12, c["crc"], crc))
        rows.append(("crc32c", f"{tag} subheader CRC-32C", c["off"] + 12, c["sub_crc"], crc))
        if c is m:
            pay = c["off"] + 128
            rows.append(("size", f"{tag} payload end at the file's end", c["off"] + 8, end, len(img)))
            rows.append(("pre_crc", f"{tag} preamble CRC-32 over payload[8:ps]", pay + 4,
                         struct.unpack_from("<I", img, pay + 4)[0], zlib.crc32(bytes(img[pay + 8:end])) & 0xFFFFFFFF))
    return rows

def header_check(stock, out, c32c=crc32c):
    """Step 5's header checks (C2 flash review A4 (a)), as (label, ok, detail): the code reproduces every value the stock
    image stores (Even's own, so a check below is judged by code proven on the vendor's values); then on the output the
    preamble CRC-32, every CRC-32C, every size, and the preamble's top byte against the stock image's."""
    try:
        srows, orows = header_rows(stock, c32c), header_rows(out, c32c)
        stop, otop = (struct.unpack_from("<I", b, mainapp(container(b))["off"] + 128)[0] >> 24 for b in (stock, out))
    except (struct.error, ValueError, IndexError) as exc:      # report, never mask
        return [("the header of the stock image and of the output can be read", False, f"{type(exc).__name__}: {exc}")]
    def n(rows, kind): return sum(1 for x in rows if x[0] == kind)
    def bad(rows, kind=None): return "; ".join(f"{lbl} @file 0x{o:x}: stored 0x{s:08x}, recomputed 0x{v:08x}"
                                               for k, lbl, o, s, v in rows if kind in (None, k) and s != v)
    pre = [x for x in orows if x[0] == "pre_crc"]
    comps = len(container(out))
    pv = f"0x{pre[0][3]:08x}" if pre else "not computed (the main app's payload runs past the file)"
    return [
        (f"the header code reproduces every value the stock image stores, Even's own ({len(srows)} fields: "
         f"{n(srows, 'crc32c')} TOC and subheader CRC-32Cs, {n(srows, 'pre_crc')} preamble CRC-32, {n(srows, 'size')} sizes)",
         not bad(srows) and n(srows, "pre_crc") == 1 and n(srows, "crc32c") == 2 * len(container(stock)), bad(srows)
         or "a component's CRC-32C or the preamble CRC-32 was not computed"),
        (f"the preamble CRC-32 over payload[8:ps], stored {pv}, is the one recomputed here: the CRC the boot program "
         f"tests at the next start, which the flasher does not check (C2 flash review A4 (a))",
         len(pre) == 1 and pre[0][3] == pre[0][4], bad(orows, "pre_crc") or bad(orows, "size")),
        (f"every component's TOC and subheader CRC-32C, recomputed here ({n(orows, 'crc32c')} fields, {comps} components)",
         not bad(orows, "crc32c") and n(orows, "crc32c") == 2 * comps, bad(orows, "crc32c") or "a payload runs past the file"),
        (f"every TOC size is its payload size + 128, every payload lies inside the file, the main app's ends at the file's "
         f"end ({n(orows, 'size')} sizes)", not bad(orows, "size"), bad(orows, "size")),
        (f"the preamble's top byte is the stock image's (0x{stop:02x}); the build writes only its low 24 bits", otop == stop,
         f"0x{otop:02x} here"),
    ]

# The C2 flash review A4 (b): the patches a build makes outside the main app's code — the header fields the append
# changes, by name, each with its reason and the check that judges its value. Step 6 resolves each to its file offset in
# the stock container (outside_fields). A patch outside the code at any other offset or width FAILS step 6 (in components
# 0 to 4, the container's header, a subheader's other fields, the preamble's other words), and so does a name here not
# written exactly once (every build appends: step 4). The next build that needs another such patch adds it here, in view.
NAMED_OUTSIDE_CODE = {
    "toc_size": "the main app's TOC entry size: the append lengthens the payload; step 5 checks it is ps + 128",
    "toc_crc": "the main app's CRC-32C in the TOC: the payload changed; step 5 recomputes it, the flasher checks it",
    "sub_ps": "the main app's payload size ps in its subheader: the append; step 5 checks the payload ends at the file's "
              "end, the flasher that the preamble length equals it",
    "sub_crc": "the main app's CRC-32C in its subheader: the payload changed; step 5 recomputes it, the flasher checks it",
    "pre_len": "the preamble length (its low 24 bits), what the boot program programs: the append; the flasher checks it "
               "equals ps, step 5 that its top byte is the stock image's",
    "pre_crc": "the preamble CRC-32 over payload[8:ps], which the boot program tests at the next start: the payload "
               "changed; step 5 recomputes it",
}

def outside_fields(stock):
    """NAMED_OUTSIDE_CODE's fields at their file offsets in the stock container: {offset: name}, each 4 bytes wide."""
    m = mainapp(container(stock))
    pay = m["off"] + 128
    return {m["toc"] + 8: "toc_size", m["toc"] + 12: "toc_crc", m["off"] + 8: "sub_ps", m["off"] + 12: "sub_crc",
            pay: "pre_len", pay + 4: "pre_crc"}

def classify_patches(patches, stock, named=NAMED_OUTSIDE_CODE):
    """C2 flash review A4 (b): each patch classed by its file offset in the stock container, in file order:
    ([(class, patch)], the OUTSIDE patches, the names in `named` not written exactly once). Class "code": inside the
    main app's code past its preamble, the old bytes' width kept; "append": the one append, at the payload's end, which
    is the file's; "header": a field named in `named`, at its offset, 4 bytes; "OUTSIDE": anything else."""
    m = mainapp(container(stock))
    pay = m["off"] + 128
    lo, hi = pay + PREAMBLE, pay + m["ps"]
    fields = {o: k for o, k in outside_fields(stock).items() if k in named}
    rows, seen = [], {k: 0 for k in named}
    for p in sorted(patches, key=lambda p: p["offset"]):
        off, n = p["offset"], len(p["old"]) // 2
        if not p["old"]: cls = "append" if off == hi == len(stock) else "OUTSIDE"
        elif len(p["new"]) != len(p["old"]): cls = "OUTSIDE"
        elif lo <= off and off + n <= hi: cls = "code"
        elif off in fields and n == 4: cls = "header"; seen[fields[off]] += 1
        else: cls = "OUTSIDE"
        rows.append((cls, p))
    return rows, [p for c, p in rows if c == "OUTSIDE"], sorted(k for k, v in seen.items() if v != 1)

def region(stock, off):
    """Where file offset `off` lies in the stock container, for a person reading step 6's list."""
    comps = container(stock)
    if off < 0x40: return "the container's header"
    if off < 0x40 + 16 * len(comps): return f"TOC entry {(off - 0x40) // 16}"
    for c in comps:
        pay = c["off"] + 128
        if c["off"] <= off < pay: return f"[{c['i']}] {c['name']}'s subheader +0x{off - c['off']:x}"
        if c["name"] == MAINAPP and pay <= off < pay + PREAMBLE: return f"the main app's preamble +0x{off - pay:x}"
        if pay <= off < pay + c["ps"]: return f"[{c['i']}] {c['name']}'s payload"
    return "past the stock image's end" if off >= len(stock) else "between components"

def entry_copies(fl, i, loc):
    """C2 F2: what `loc` holds just before instruction i of Flow fl, along every path back through register moves and
    stack spills (a copy with no offset): ("entry", reg) for a path that reaches the function's entry holding the entry's
    `reg`, else the index of the instruction whose write it holds (origins with the register named)."""
    out, seen, work = set(), set(), [(i, loc)]
    while work:
        j, l = work.pop()
        if (j, l) in seen: continue
        seen.add((j, l))
        if j == 0: out.add(("entry", l))
        for p in fl.pred[j]:
            e = fl.effect(p, l)
            if e is None or fl.cond[p]: work.append((p, l))
            if e is None: continue
            if e[0] == "copy" and e[2] == 0: work.append((p, e[1]))
            else: out.add(p)
    return out

def frame_gone(fl, i):
    """C2 F2's fix round: on every path back from instruction i, either a pop of lr (not of pc) comes before any push,
    sp decrease or call (the frame released, lr restored), or the function's entry is reached with none of them (no frame
    was made: clang shrink-wraps the hook's no-context path, so its tail call runs before the push). The copy hook's
    check (Flow.released) is not changed."""
    seen, work = set(), [i]
    while work:
        j = work.pop()
        if j == 0: continue                                     # the entry, nothing pushed on this path
        for p in fl.pred[j]:
            if p in seen: continue
            seen.add(p)
            c, ops = fl.core[p], fl.insns[p][2]
            if c.startswith("pop") and re.search(r"\blr\b", ops) and not re.search(r"\bpc\b", ops) and not fl.cond[p]:
                continue                                        # released on this path
            d = fl.sp_delta(p)
            if d is None or d < 0 or CALL_OR_SVC.match(c): return False
            work.append(p)
    return True

def input_hook_exits(dis, name=INPUT_HOOK, target=INPUT_DISPATCH):
    """C2 F2 (§6.2: the hook never consumes): (problems, tail calls) of function `name` in parse_dis's output. Every exit
    must be a tail call — a `bx` through a register holding `target` on every path, or a branch to it — made with the
    frame released (a pop of lr, not of pc, on every path back, as the copy hook's stock path is read) and with r0 and r1
    holding the entry's r0 and r1 on every path (the record and its length, unchanged). A return, a call or tail call
    of anything else, and a jump whose target is not read are problems."""
    if name not in dis: return [f"{name} is not in the built object"], 0
    fl = Flow(name, dis[name])
    probs, tails = [], 0
    for i, (a, mn, ops) in enumerate(fl.insns):
        c, o = fl.core[i], ops.replace(" ", "")
        where = f"0x{a:x} {mn} {ops}"
        if (c == "bx" and o.startswith("lr")) or (c.startswith(("pop", "ldm")) and re.search(r"\bpc\b", ops)) or \
                (c.startswith("ldr") and o.startswith("pc,")):
            probs.append(f"{where}: a return, not the stock dispatcher's tail call"); continue
        ck = call_kind(fl.insns, i, name)
        if ck is None: continue
        if ck[0] == "none": probs.append(f"{where}: {ck[1]}"); continue
        tail = c in ("b", "bx") or (re.fullmatch(r"b" + COND, c) is not None)
        if not tail: continue                                  # a call: it returns into the hook
        k = call_constant(fl, i, ck[1]) if ck[0] == "reg" else None
        if k != target: probs.append(f"{where}: a tail call of " + (f"0x{k:08x}" if k is not None else str(ck[1])) +
                                     f", not 0x{target:08x} on every path"); continue
        if fl.cond[i]: probs.append(f"{where}: a conditional tail call"); continue
        if not frame_gone(fl, i): probs.append(f"{where}: the frame is not released on every path")
        for q in ("r0", "r1"):
            got = entry_copies(fl, i, q)
            if got != {("entry", q)}:
                probs.append(f"{where}: {q} is not the entry's {q} on every path ({sorted(map(str, got))})")
        tails += 1
    if tails == 0: probs.append("no tail call of the stock dispatcher found")
    return probs, tails

def desc_target(desc):
    """(kind, symbol) a site's description names, else None."""
    m = re.match(r"(bl|b\.w)\s+([A-Za-z_]\w*)", desc)
    return (m.group(1), m.group(2)) if m else DESC_TARGETS.get(desc)

def symbol_at(syms, a):
    """(name, offset into it) of the built block's function holding run address a, else None."""
    for lo, size, name in syms or ():
        if lo <= a < lo + size: return name, a - lo
    return None

INSN = re.compile(r"^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$")
FUNC = re.compile(r"^([0-9a-f]+) <([^>]+)>:$")

RELOC = re.compile(r"^\s+([0-9a-f]+):\s+(R_ARM_\w+)\s+(\S+)\s*$")
BRANCH_RELOC = re.compile(r"^R_ARM_THM_(CALL|JUMP\d+)$")

def parse_dis(text):
    """{function: [(addr, mnemonic, operands)]} from llvm-objdump -dr output of one object. C1-R6 A6-2 (b): a
    relocation line names what the instruction above it really refers to. A call or branch's operands become its
    target from the relocation (`0xADDR <symbol>`; a symbol that is no function of this object leaves no target, which
    step 7 FAILS); any other relocated instruction keeps its destination and its source becomes `<reloc TYPE symbol>`
    (a movw/movt pair's operand is a pc-relative fixup's part, not a constant)."""
    out, cur, entry, rel = {}, None, {}, []
    for line in text.splitlines():
        m = FUNC.match(line)
        if m: cur = m.group(2); out[cur] = []; entry[cur] = int(m.group(1), 16); continue
        m = RELOC.match(line)
        if m and cur is not None and out[cur]:
            rel.append((cur, len(out[cur]) - 1, m.group(2), m.group(3))); continue
        m = INSN.match(line)
        if m and cur is not None:
            out[cur].append((int(m.group(1), 16), m.group(2), m.group(3).split("@")[0].strip()))
    for f, k, typ, sym in rel:
        a, mn, ops = out[f][k]
        if BRANCH_RELOC.match(typ):
            ops = f"0x{entry[sym]:x} <{sym}>" if sym in entry else f"<reloc {typ} {sym}: no function of this object>"
        else:
            ops = ops.split(",")[0].strip() + f", <reloc {typ} {sym}>"
        out[f][k] = (a, mn, ops)
    return out

BRANCH = re.compile(r"^(b|bl|blx|cbz|cbnz)(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)?(\.w|\.n)?$")
TARGET = re.compile(r"0x([0-9a-f]+)\s*<([^>+]+)(\+0x[0-9a-f]+)?>")

def branch_target(mn, ops):
    """(address, symbol, offset-in-symbol) of a direct branch, or None."""
    if not BRANCH.match(mn): return None
    t = TARGET.search(ops)
    if not t: return None
    return int(t.group(1), 16), t.group(2), int(t.group(3)[1:], 16) if t.group(3) else 0

def frames(su_text):
    """{function: (bytes, qualifier)} from a -fstack-usage report."""
    out = {}
    for line in su_text.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            out[parts[0].rsplit(":", 1)[-1]] = (int(parts[1]), parts[2].strip())
    return out

def call_constant(fl, i, reg):
    """C1-R6 A6-2 (a): the constant `reg` holds at instruction i of Flow fl (a call through it), read along every path
    back (a movw/movt pair, a move, an add of an immediate): the value when every path gives that one constant, else
    None (a path that loads it, reaches the function's entry or cannot be read). Code order, which this replaces, took
    the pair nearest the call and missed a path that branched past it (focused read A, plant n7g)."""
    v = fl.values(i, reg)
    k = next(iter(v)) if len(v) == 1 else None
    return k[1] if k is not None and k[0] == "const" else None

def call_kind(insns, i, name):
    """What instruction i of function `name` is as a call: ("reg", register) for a call or tail call through a
    register (blx, bx other than bx lr), ("direct", symbol) for a bl or a branch into another function, ("none",
    why) for a call or a write of pc whose target is not read (a relocation to no function of this object; a mov,
    add or ldr into pc that is no return), else None."""
    _, mn, ops = insns[i]
    o = ops.replace(" ", "")
    if mn.startswith("blx") or (mn.startswith("bx") and not o.startswith("lr")):
        return ("reg", ops.split()[0] if ops else "?")
    t = branch_target(mn, ops)
    if t is not None:
        if t[1] != name: return ("direct", t[1])
        if not IS_CALL.match(re.sub(r"\.(w|n)$", "", mn)): return None          # flow inside the function
        return ("direct", name) if t[2] == 0 else ("none", f"{mn} {ops} (a call into its own function's middle)")
    if BRANCH.match(mn): return ("none", f"{mn} {ops} (a call or branch whose target is not read)")
    if o.startswith("pc,") and not re.match(r"(cmp|cmn|tst|teq)", mn) and not re.fullmatch(r"pc,\[sp\],#\d+", o):
        return ("none", f"{mn} {ops} (writes pc: a jump the call graph cannot follow)")
    return None

class StockCode:
    """The stock main app's instructions, by run address, decoded on demand with llvm-objdump from an ELF
    wrapper of the app's code in the temporary directory (the stock image itself is only read). An
    instruction decoded at an address control flow reaches is decoded right whatever window it came from:
    Thumb decoding is fixed by its start."""
    def __init__(self, stock, lo, hi, delta, td):
        self.base, self.size, self.insn, self.decodes = lo + delta, hi - lo, {}, 0
        (td / "stockapp.bin").write_bytes(stock[lo:hi])
        tool = next((t for t in (shutil.which(x) or (x if os.path.isabs(x) and os.access(x, os.X_OK) else None)
                                 for x in LLVM_OBJCOPY) if t), None)
        if tool is None: raise RuntimeError(f"llvm-objcopy not found (looked for {', '.join(LLVM_OBJCOPY)})")
        subprocess.run([tool, "-I", "binary", "-O", "elf32-littlearm",
                        "--rename-section=.data=.text,alloc,load,readonly,code,contents", "stockapp.bin", "stockapp.elf"],
                       check=True, cwd=td, capture_output=True)
        self.elf, self.raw = td / "stockapp.elf", stock[lo:hi]
    def inside(self, a): return 0 <= a - self.base < self.size
    def at(self, a):
        if a not in self.insn:
            if not self.inside(a): return None
            off = a - self.base
            self.decodes += 1
            d = subprocess.run([objdump_tool(), "-d", "--no-show-raw-insn", "--triple=thumbv8.1m.main", "--mcpu=cortex-m55",
                                f"--start-address={off}", f"--stop-address={min(off + 0x200, self.size)}", str(self.elf)],
                               capture_output=True, text=True, check=True)
            prev = None
            for line in d.stdout.splitlines():
                m = INSN.match(line)
                if not m: continue
                ad = int(m.group(1), 16) + self.base
                ops = re.sub(r"0x([0-9a-f]+)\s*<_binary_\w+?(\+0x[0-9a-f]+)?>",
                             lambda k: "0x%08x" % ((int(k.group(1), 16) + self.base) & 0xFFFFFFFF), m.group(3).split("@")[0].strip())
                if prev is not None and prev[0] not in self.insn: self.insn[prev[0]] = (prev[1], prev[2], ad - prev[0])
                prev = (ad, m.group(2), ops)
        return self.insn.get(a)
    def u8(self, a): return self.raw[a - self.base]
    def u16(self, a): return self.raw[a - self.base] | self.raw[a - self.base + 1] << 8

COND = "(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)"
def reglist(ops):
    """(count, holds pc) of a register list {…}, ranges counted."""
    m = re.search(r"\{([^}]*)\}", ops)
    n = 0
    for x in (m.group(1).split(",") if m else []):
        k = re.match(r"\s*[rsd](\d+)\s*-\s*[rsd](\d+)", x)
        n += int(k.group(2)) - int(k.group(1)) + 1 if k else 1
    return n, bool(m) and "pc" in m.group(1)
def immediate(ops):
    m = re.search(r"#(-?0x[0-9a-f]+|-?\d+)", ops)
    return int(m.group(1), 0) if m else None

class StockWalk:
    """The deepest static chain of stock code from an entry, for an estimate (graded I, as §5.2's walk):
    control flow followed from the entry (conditional branches both ways, a b as flow, so a tail call is
    walked in its caller's frame), the sp depth tracked through push/pop, sub/add sp, vpush/vpop, writeback
    stores and an r7 frame pointer; bl walked as a call at the depth it is made from; a call that does not
    return ends its path; jump tables bounded by their cmp. Listed, not followed: calls through a register,
    calls outside the app, and recursion (the back edge cut). Anything else the walk cannot bound raises."""
    def __init__(self, code):
        self.code, self.memo, self.onpath, self.listed = code, {}, set(), []
    def fn(self, entry):
        """(bytes, chain, returns) for the function at `entry`."""
        if entry in self.memo: return self.memo[entry]
        if entry in self.onpath:
            self.listed.append(f"recursion into 0x{entry:08x} (cut)"); return (0, [], True)
        self.onpath.add(entry)
        best, returns, seen = (0, [f"0x{entry:08x} 0"]), False, {}
        work = [(entry, 0, None)]
        def note(d, chain=None):
            nonlocal best
            if d > best[0]: best = (d, chain if chain is not None else [f"0x{entry:08x} {d}"])
        while work:
            a, d, r7 = work.pop()
            cmp_reg = None
            while True:
                if seen.get(a, -1) >= d: break
                seen[a] = d
                i = self.code.at(a)
                if i is None: raise RuntimeError(f"0x{a:08x} (in the walk of 0x{entry:08x}) is not code the walk can decode")
                mn, ops, size = i
                base = re.sub(r"\.(w|n)$", "", mn)
                o = ops.replace(" ", "")
                cond = re.fullmatch(r"(b|pop|bx|ldr|ldm)" + COND, base)
                nxt = a + size
                if base == "cmp" and re.fullmatch(r"r\d+,#(0x[0-9a-f]+|\d+)", o): cmp_reg = (a, o.split(",")[0], immediate(ops))
                if base == "push" or (base.startswith("stmdb") and o.startswith("sp!")):
                    d += 4 * reglist(ops)[0]
                elif base == "vpush":
                    d += (8 if "{d" in o else 4) * reglist(ops)[0]
                elif base in ("sub", "subw") and o.startswith("sp,"):
                    k = immediate(ops)
                    if k is None or re.match(r"sp,(sp,)?r(?!7,)", o):
                        raise RuntimeError(f"0x{a:08x} {mn} {ops}: sp moved by a register (a frame not bounded at build)")
                    if o.startswith("sp,r7,"):
                        if r7 is None: raise RuntimeError(f"0x{a:08x} {mn} {ops}: sp from r7, r7 not known")
                        d = r7 + k
                    else: d += k
                elif base in ("add", "addw") and o.startswith("sp,"):
                    k = immediate(ops)
                    if k is None: raise RuntimeError(f"0x{a:08x} {mn} {ops}: sp moved by a register")
                    d -= k
                elif base == "str" and re.search(r"\[sp,#-\d+\]!", o):
                    d += -int(re.search(r"\[sp,#(-\d+)\]!", o).group(1))
                elif base == "mov" and o == "r7,sp": r7 = d
                elif base == "add" and o.startswith("r7,sp,"): r7 = d - immediate(ops)
                elif base == "mov" and o == "sp,r7":
                    if r7 is None: raise RuntimeError(f"0x{a:08x}: sp from r7, r7 not known")
                    d = r7
                elif base in ("pop", "vpop") or (base.startswith("ldm") and o.startswith("sp!")):
                    n, haspc = reglist(ops)
                    d -= (8 if base == "vpop" and "{d" in o else 4) * n
                    if haspc: returns = True; break
                elif base == "ldr" and re.search(r"\[sp\],#\d+", o):
                    d -= immediate(ops.split("]")[1])
                    if o.startswith("pc,"): returns = True; break
                elif base == "bx":
                    if o.startswith("lr"): returns = True; break
                    self.listed.append(f"0x{a:08x} bx {ops} (a tail call through a register)"); returns = True; break
                elif cond and cond.group(1) in ("pop", "bx", "ldr", "ldm"):
                    pass                                     # inside an IT block: a conditional return, the path goes on
                elif base == "bl":
                    t = int(re.search(r"0x[0-9a-f]+", ops).group(0), 16)
                    if not self.code.inside(t):
                        self.listed.append(f"0x{a:08x} bl 0x{t:08x} (outside the app: not walked)")
                    else:
                        c = self.fn(t)
                        note(d + c[0], [f"0x{entry:08x} {d}"] + c[1])
                        if not c[2]: break                   # a call that does not return: nothing after it runs
                elif base == "blx":
                    self.listed.append(f"0x{a:08x} blx {ops} (through a register)")
                elif base in ("b", "cbz", "cbnz") or (cond and cond.group(1) == "b"):
                    t = int(re.search(r"0x[0-9a-f]+", ops).group(0), 16)
                    if base == "b": note(d); a = t; continue
                    work.append((t, d, r7))
                elif base in ("tbb", "tbh"):
                    reg = re.search(r"\[pc,(r\d+)", o)
                    if not (reg and cmp_reg and cmp_reg[1] == reg.group(1) and a - cmp_reg[0] <= 8):
                        raise RuntimeError(f"0x{a:08x} {mn} {ops}: a jump table whose bound the walk cannot read")
                    for j in range(cmp_reg[2] + 1):
                        e = self.code.u8(a + 4 + j) if base == "tbb" else self.code.u16(a + 4 + 2 * j)
                        work.append((a + 4 + 2 * e, d, r7))
                    break
                elif o.startswith("pc,") and base not in ("cmp", "cmn", "tst", "teq"):
                    raise RuntimeError(f"0x{a:08x} {mn} {ops}: writes pc")
                note(d)
                if d > 0x1000: raise RuntimeError(f"0x{entry:08x}: a path deeper than 4 KiB (a loop that pushes?)")
                a = nxt
        self.onpath.discard(entry)
        self.memo[entry] = (best[0], best[1], returns)
        return self.memo[entry]

# C1-R5 A-N7: a call through a register in Damage code whose callee is read from a stock record rather than built from
# a constant, resolved by name (a person read the source): damage_refresh_hook's partial path calls the active panel
# record's +0x2C entry (damage_ext.c: `*(panel_partial_fn *)(ops + 0x2cu)`, taken only when ops == DMG_PANEL_JBD4010),
# so its callee is the word at DMG_PANEL_JBD4010 + 0x2C in the stock image (JBD4010 FUN_00592CB4, damage_ext.c's
# comment). Each entry answers ONE such call in its function; a second one is not resolved. C1-R6 note 5e: an entry binds
# only to a call whose register is loaded, on every path, by `ldr rN, [rM, #0x2C]` with rM holding the record's address
# (a constant on every path) — not to the first call the walk could not resolve.
RECORD_CALLS = {"damage_refresh_hook": ("DMG_PANEL_JBD4010", 0x2C, "damage_ext.c")}

def record_calls(code):
    """{function: [(record address, entry offset, stock entry)]} for RECORD_CALLS, the record's address read from its
    define in the patch source and the entry from the stock image; raises when either is not found."""
    out = {}
    for f, (name, off, src) in RECORD_CALLS.items():
        m = re.search(rf"^#define\s+{name}\s+(0x[0-9a-fA-F]+)u?\b", (PATCHES / src).read_text(), re.M)
        if not m: raise RuntimeError(f"{name} not found in patches/{src}")
        a = int(m.group(1), 16) + off
        if not (code.inside(a) and code.inside(a + 3)): raise RuntimeError(f"{name} + 0x{off:x} = 0x{a:08x} is not in the stock app")
        out[f] = [(int(m.group(1), 16), off, int.from_bytes(code.raw[a - code.base:a - code.base + 4], "little"))]
    return out

def record_load(fl, i, reg, rec, off):
    """C1-R6 note 5e: on every path back from instruction i, `reg` was loaded by `ldr reg, [rM, #off]` and rM held
    `rec` (a constant on every path)."""
    srcs = fl.origins(i, reg)
    for j in srcs:
        mem = MEM.search(fl.insns[j][2]) if isinstance(j, int) else None
        if not mem or fl.core[j] != "ldr" or mem.group(2) or mem.group(3) is not None: return False
        parts = [x.strip() for x in mem.group(1).split(",")]
        if len(parts) != 2 or not parts[1].startswith("#") or int(parts[1][1:], 0) != off: return False
        if call_constant(fl, j, parts[0]) != rec: return False
    return bool(srcs)

def damage_worst(root, calls, fr, flows, walk, named=None):
    """The deepest stack under the Damage function `root`: along every static Damage chain from it, the
    frames so far plus, at each call through a register to a constant stock address, that stock code's
    walked chain. (bytes, chain, listed, unresolved) — listed: what the stock walk listed (stock code's own calls
    through a register, calls outside the app, recursion); unresolved: Damage code's calls through a register whose
    constant was not found on every path, and calls whose target is not read, which the total cannot count (C1-R5
    A-N7: a check FAILS on them). Raises for a cycle or a frame the build does not bound."""
    listed, unresolved, memo, onpath = [], [], {}, set()
    named = {f: list(v) for f, v in (named or {}).items()}
    def go(f):
        if f in memo: return memo[f]
        if f in onpath: raise RuntimeError(f"a cycle in the static call graph through {f}: unbounded")
        if f not in fr: raise RuntimeError(f"no -fstack-usage frame for {f}")
        size, qual = fr[f]
        if qual != "static": raise RuntimeError(f"{f}'s frame is {qual} ({size} B): not bounded at build")
        onpath.add(f)
        best = (size, [f"{f} {size}"])
        fl = flows.get(f)
        for i in range(len(fl.insns) if fl else 0):
            ck = call_kind(fl.insns, i, f)
            if ck is None or ck[0] == "direct": continue
            if ck[0] == "none": unresolved.append(f"{f}: {ck[1]}"); continue
            mn, reg = fl.insns[i][1], ck[1]
            k = call_constant(fl, i, reg)
            if k is None and walk is not None:
                hit = next((e for e in named.get(f, ()) if record_load(fl, i, reg, e[0], e[1])), None)
                if hit is not None:
                    named[f].remove(hit); k = hit[2]
                    listed.append(f"{f}: {mn} {reg} = 0x{k:08x} (a stock record's entry, loaded from 0x{hit[0]:08x} + "
                                  f"0x{hit[1]:x}, resolved by name: RECORD_CALLS)")
            if k is None or walk is None:
                unresolved.append(f"{f}: {mn} {reg}" + (f" = 0x{k:08x}" if k is not None else "") + " (not walked)"); continue
            s = walk.fn(k & ~1)
            if size + s[0] > best[0]: best = (size + s[0], [f"{f} {size}", f"stock 0x{k & ~1:08x} {s[0]}"] + s[1][1:])
        for c in sorted(calls.get(f, ())):
            d = go(c)
            if size + d[0] > best[0]: best = (size + d[0], [f"{f} {size}"] + d[1])
        onpath.discard(f)
        memo[f] = best
        return best
    w = go(root)
    return w[0], w[1], listed + (walk.listed if walk else []), unresolved

def static_chain(f, calls, fr, memo=None, onpath=None):
    """(bytes, chain) of f's deepest static chain of Damage functions, f's own frame included (module level since C2
    F2, so --selftest keeps step 7's 1 KiB plant)."""
    memo = {} if memo is None else memo
    onpath = set() if onpath is None else onpath
    if f in memo: return memo[f]
    if f in onpath: raise RuntimeError(f"a cycle in the static call graph through {f}: unbounded")
    if f not in fr: raise RuntimeError(f"no -fstack-usage frame for {f}")
    size, qual = fr[f]
    if qual != "static": raise RuntimeError(f"{f}'s frame is {qual} ({size} B): not bounded at build")
    onpath.add(f)
    best = (0, [])
    for c in sorted(calls.get(f, ())):
        d = static_chain(c, calls, fr, memo, onpath)
        if d[0] > best[0]: best = d
    onpath.discard(f)
    memo[f] = (size + best[0], [f"{f} {size}"] + best[1])
    return memo[f]

def ui_task_check(r, calls, fr, flows, walk, named, roots=None):
    """Step 7 on the ui_task (C2 F2; C3 X2, C3-decisions U): each Damage root that runs there — the input hook, and the one
    new site's damage_container_destroy — with its Damage chain and the stock code it calls at a constant address walked as
    the copy hook's is (a stock function it tail-calls counted inside its frame, which is more than it uses: a tail call
    releases the frame first), against the ui_task's stack less the stock frames above its site and the exception frames.
    `walk` makes a fresh stock walk per root (None: no stock code walked, the self-test's plants); `named` the records'
    entries (RECORD_CALLS)."""
    for root, above, what in (UI_TASK_ROOTS if roots is None else roots):
        if root not in fr:
            r.check(f"{root} has a frame in the build", False, "no -fstack-usage frame"); continue
        w = damage_worst(root, calls, fr, flows, walk() if walk else None, named)
        total = above + w[0] + EXC_FRAMES
        r.note(f"{root} with the stock code it calls at a constant address walked: {w[0]} B = " + " -> ".join(w[1])
               + f"; {len(w[2])} stock sites listed, not followed; the ui_task's stack leaves {UI_TASK_STACK - total} B "
               "for any frame this total does not count")
        r.check(f"{root}'s walked depth on the ui_task: {above} B {what} + {w[0]} B + {EXC_FRAMES} exception frames = "
                f"{total} B <= 0x{UI_TASK_STACK:x} (the frames V: C3-decisions M), every call through a register in its "
                f"Damage code walked ({len(w[3])} not)", total <= UI_TASK_STACK and not w[3],
                (f"{total - UI_TASK_STACK} B over; " if total > UI_TASK_STACK else "") + "; ".join(w[3]))

def stack_check(b, r):
    fr = frames(b["su"])
    dis = parse_dis(b["dis"])
    flows = {f: Flow(f, insns) for f, insns in dis.items()}
    calls, indirect, untargeted, nreg, nconst = {}, {}, [], 0, 0
    for f, fl in flows.items():
        cs, ind = set(), []
        for i in range(len(fl.insns)):
            ck = call_kind(fl.insns, i, f)
            if ck is None and i in fl.jumps:            # C2 F0, limit 1: a table branch's targets are not read
                untargeted.append(f"{f}: {fl.insns[i][1]} {fl.insns[i][2]} (a computed jump: its targets are not read)")
            if ck is None: continue
            if ck[0] == "direct": cs.add(ck[1])        # a call, or a branch into another function (a tail call)
            elif ck[0] == "none": untargeted.append(f"{f}: {ck[1]}")
            else:
                k = call_constant(fl, i, ck[1])
                nreg += 1; nconst += k is not None
                ind.append(f"{fl.insns[i][1]} {ck[1]}" + (f" = 0x{k:08x}" if k is not None else ""))
        calls[f], indirect[f] = cs, ind
    # C1-R6 A6-2 (b): every call graph below reads the relocations; a call whose target is not read FAILS here
    relocated = {int(m.group(1), 16) for m in map(RELOC.match, b["dis"].splitlines()) if m and BRANCH_RELOC.match(m.group(2))}
    reach, todo = set(), [HOOK, REFRESH_HOOK, THREAD_FN]
    while todo:
        f = todo.pop()
        if f in reach or f not in dis: continue
        reach.add(f); todo += sorted(calls.get(f, ()))
    near = [f"{f} 0x{a:x}" for f in sorted(reach) for a, _, _ in dis[f] if a in relocated]
    r.note(f"calls and branches read from their relocations: {len(relocated)} in the object, {len(near)} in the "
           f"{len(reach)} functions reachable from {HOOK}, {REFRESH_HOOK} and {THREAD_FN}" + (": " + ", ".join(near) if near else "")
           + f"; calls through a register: {nreg}, {nconst} resolved to one constant on every path")
    r.check(f"every call and branch in the built object has its target read (C1-R6 A6-2 b: {len(relocated)} from "
            f"relocations)", not untargeted, "; ".join(untargeted))
    memo = {}
    def depth(f): return static_chain(f, calls, fr, memo)
    def walk_indirect(f, seen):
        if f in seen: return []
        seen.add(f)
        out = [f"{f}: {x}" for x in indirect.get(f, ())]
        for c in sorted(calls.get(f, ())): out += walk_indirect(c, seen)
        return out
    try:
        hook = fr[HOOK][0]
        r.note(f"{HOOK}'s frame: {hook} B ({fr[HOOK][1]})")
        eng = depth(ENGINE_FN)
        r.note(f"the engine path: {eng[0]} B = " + " -> ".join(eng[1]))
        callee = max((depth(c) for c in calls[HOOK]), key=lambda d: d[0], default=(0, []))
        r.note(f"the hook's deepest static callee chain: {callee[0]} B = " + " -> ".join(callee[1]))
        ind = walk_indirect(HOOK, set())
        if ind: r.note("calls through a register under the hook, not followed (stock code): " + "; ".join(ind))
        room = TASK_STACK - TASK_FRAME - STOCK_COPY_CHAIN - EXC_FRAMES
        r.check(f"the hook's frame {hook} B fits the room its in-frame stock copy (the fb == 0 path) leaves, "
                f"{room} B = 0x{TASK_STACK:x} - {TASK_FRAME} - {STOCK_COPY_CHAIN} - {EXC_FRAMES}", hook <= room)
        worst = TASK_FRAME + hook + max(STOCK_COPY_CHAIN, callee[0]) + EXC_FRAMES
        r.check(f"the display task's worst path {worst} B = {TASK_FRAME} + {hook} + max({STOCK_COPY_CHAIN} stock copy, "
                f"{callee[0]} deepest callee; the engine path {eng[0]}) + {EXC_FRAMES} <= 0x{TASK_STACK:x}",
                worst <= TASK_STACK, f"{worst - TASK_STACK} B over")
        # C1-R1 item 5: the engine path never sets a new worst on the display task — Damage's own callee chain
        # under the hook stays within the chain of the stock copy it stands beside (§5.2's figure, an
        # estimate: a static walk of BL and tail branches, graded I there)
        r.check(f"Damage's own callee chain under the copy hook, {callee[0]} B, stays within the stock copy's chain, "
                f"{STOCK_COPY_CHAIN} B (an estimate: Damage FIRMWARE.md §5.2's static walk, graded I)",
                callee[0] <= STOCK_COPY_CHAIN, f"{callee[0] - STOCK_COPY_CHAIN} B over: the engine path would set the "
                "display task's worst")
        # the hook's stock path: a tail call — r0 = the stock copy, the frame released (pop restores lr,
        # not pc), then bx r0. C1-R6 A6-2's class: r0's constant and the pop are read along every path back from
        # the bx, not in code order (the 8, then 6, instructions before it)
        tails, inframe = 0, 0
        fl = flows[HOOK]
        for i, (a, mn, ops) in enumerate(fl.insns):
            if mn == "bx" and ops.split()[0] == "r0" and call_constant(fl, i, "r0") == STOCK_COPY and fl.released(i):
                tails += 1
            if mn == "blx" and ops.split()[0] == "r0" and call_constant(fl, i, "r0") == STOCK_COPY:
                inframe += 1
        # §5.2 (V): the stock path is a tail call and the one in-frame stock copy is the fb == 0 path's; a
        # second in-frame copy is a stock path that stopped being a tail call (its copy runs under the hook)
        r.check(f"the hook's stock path is a tail call: `pop {{…, lr}}; bx r0` to 0x{STOCK_COPY:08x} "
                f"({tails} found), and its one in-frame copy is the fb == 0 path's ({inframe} found)",
                tails >= 1 and inframe == 1)
    except (RuntimeError, KeyError) as exc:
        r.check("the stack walk", False, f"{type(exc).__name__}: {exc}")
    # C1-R1 item 6: the engine thread's own stack, a check. Its Damage frames (-fstack-usage), the stock code
    # it calls at a constant address (the gate try, the queue put, the give, the flags wait) walked in the
    # stock image, and the exception frames, against DMG_ENG_STACK less the top's round-down.
    try:
        m = THREAD_STACK_DEFINE.search((PATCHES / "damage_motion.c").read_text())
        if not m: raise RuntimeError("DMG_ENG_STACK not found in patches/damage_motion.c")
        room = int(m.group(1)) - THREAD_TOP_ROUND
        stock, lo, hi, delta, td = b["stock"]
        code = StockCode(stock, lo, hi, delta, td)          # one decode cache; a walk per root, so each lists all it skips
        tw = damage_worst(THREAD_FN, calls, fr, flows, StockWalk(code))
        total = tw[0] + EXC_FRAMES
        r.note(f"the engine thread's deepest chain: {tw[0]} B = " + " -> ".join(tw[1]))
        if tw[2]: r.note(f"not followed under the engine thread ({len(tw[2])}): " + "; ".join(tw[2]))
        r.check(f"the engine thread's stack: {tw[0]} B (its Damage frames and the stock code it calls, walked) + "
                f"{EXC_FRAMES} exception frames = {total} B <= {room} B ({m.group(1)} less the top's {THREAD_TOP_ROUND}-B "
                f"round-down; an estimate, graded I as §5.2's)", total <= room, f"{total - room} B over")
        # C1-R5 A-N7: a call through a register in Damage's own code under the thread whose constant was not found
        # is stock code the total does not count
        r.check(f"every call through a register in Damage's code under the engine thread is walked ({len(tw[3])} not)",
                not tw[3], "; ".join(tw[3]) + " — its callee's stack is not in the total")
        sc = StockWalk(code).fn(STOCK_COPY - 1)
        r.note(f"cross-check of the stock walk: the stock copy 0x{STOCK_COPY - 1:08x} walks to {sc[0]} B "
               f"(§5.2's figure, used above: {STOCK_COPY_CHAIN})")
        # C1-R5 A-N7: the Damage code the display task calls at its copy and refresh sites (both in the task's
        # FUN_00473C44, frame TASK_FRAME), with the stock code it calls at a constant address walked the same way,
        # is checked against the task's stack, as the thread is: 0x800 - 56 - 212
        bound = TASK_STACK - TASK_FRAME - EXC_FRAMES
        for root in (HOOK, REFRESH_HOOK):
            if root not in fr:
                r.check(f"{root} has a frame in the build", False, "no -fstack-usage frame"); continue
            dw = damage_worst(root, calls, fr, flows, StockWalk(code), record_calls(code))
            r.note(f"{root} with the stock code it calls at a constant address walked: {dw[0]} B = "
                   + " -> ".join(dw[1]) + f"; {len(dw[2])} stock sites listed, not followed")
            r.check(f"{root}'s walked depth {dw[0]} B <= {bound} B = 0x{TASK_STACK:x} - {TASK_FRAME} task frame - "
                    f"{EXC_FRAMES} exception frames (V, read on the installed image: C3-decisions M), every call through a register in "
                    f"its Damage code walked ({len(dw[3])} not)", dw[0] <= bound and not dw[3],
                    (f"{dw[0] - bound} B over; " if dw[0] > bound else "") + "; ".join(dw[3]))
        # C2 F2: the input hook on the ui_task (§6.2); C3 X2: and the destroy site's function (§7.3)
        ui_task_check(r, calls, fr, flows, lambda: StockWalk(code), record_calls(code))
        r.note(f"the stock walk decoded {len(code.insn):,} instructions in {code.decodes} windows")
    except (RuntimeError, KeyError, subprocess.CalledProcessError, OSError) as exc:
        r.check("the engine thread's stack walk", False, f"{type(exc).__name__}: {exc}")

# C1-R2 A-N2, C1-R5 A-S2: which loads and stores reach the busy word. A memory operand [rN, #imm] (or [rN], or a
# post-indexed [rN], #k) addresses imm plus what rN holds. What rN holds is read back along the function's control flow
# (Flow below: every path that reaches the access, not code order — a code-order search stopped at another path's
# epilogue or at a spill it could not follow, and passed a store it could not place, review pass 2 finding 2), through
# moves, adds and subtracts of an immediate, writeback, and spills to stack slots (str and strd). Each path ends at a
# base pointer (the function's argument, a call's result, a pointer loaded from memory: the struct's base, offset 0),
# a constant, the stack or a pc-relative address (not the struct), a base plus a register (an element of an array or a
# buffer: the compiler reaches a field at a constant offset with an immediate, which the step checks the word's offset
# fits), or something the walk cannot read (a call-clobbered register, a value a pop restored, any other operation).
IS_CALL = re.compile(r"^blx?" + COND + r"?$")
SP_SLOT = re.compile(r"^\[sp(?:,\s*#(0x[0-9a-f]+|\d+))?\]$")
MEM = re.compile(r"\[([^\]]*)\](!?)(?:\s*,\s*#(-?0x[0-9a-f]+|-?\d+))?")
CALL_CLOBBERED = ("r0", "r1", "r2", "r3", "r12", "lr")
WIDTH = {None: 4, "b": 1, "sb": 1, "h": 2, "sh": 2, "d": 8}
ACCESS = re.compile(r"^(ldr|str)(ex)?(b|h|d|sb|sh)?$")
NO_DEST = re.compile(r"^(str\w*|stm\w*|push|vst\w*|cmp|cmn|tst|teq|it[te]*|dmb|dsb|isb|nop|cbz|cbnz|msr|clrex|pld|bkpt|"
                     r"udf|svc|b|bx|wfi|wfe|sev|cpsie|cpsid)$")
# C2 F0, limit 4: the instructions that write two registers, the first two operands — the long multiplies, v8.1-M's
# long shifts and a vmov to two core registers
TWO_DEST = re.compile(r"^([us](mull|mlal|maal|mlal(bb|bt|tb|tt)|mlaldx?|mlsldx?)|asrl|lsll|lsrl|sqrshrl|sqshll|srshrl|"
                      r"uqrshll|uqshll|urshrl|vmov(\.\w+)?)$")

# C2 F0b (the focused read's A1 and A5): a stack_pass set holds offsets from sp (ints); None, an offset not read, always
# with ("low", L), the least offset it may hold (-inf when that is not read either); and NOCOPY, "on some path this
# holds no copy of sp", which a join adds for a location one side lacks. A set is read as "holds sp + k" (the one write
# of a slot, a load's one value) only when it is {k}: never with NOCOPY or None in it.
NOCOPY = "no copy"
CALL_OR_SVC = re.compile(r"^(blx?" + COND + r"?|svc)$")     # A8: an svc's handler reads and writes like a call's callee

def stack_set(v):
    """A stack_pass set in its one form: past 8 offsets, or with one not read, {None, ("low", the least)} (never read as
    "is", so it needs no NOCOPY); NOCOPY kept beside offsets; empty when it holds no copy."""
    offs = sorted(x for x in v if isinstance(x, int))
    lows = [x[1] for x in v if isinstance(x, tuple)] or ([float("-inf")] if None in v else [])
    if None in v or len(offs) > 8: return frozenset({None, ("low", min(lows + offs[:1]))})
    return frozenset(offs + [NOCOPY]) if offs and NOCOPY in v else frozenset(offs)

def stack_low(v):
    """A5: the least offset a set may hold (inf for none)."""
    return min([x for x in v if isinstance(x, int)] + [x[1] for x in v if isinstance(x, tuple)], default=float("inf"))

def stack_covers(v, imm, w, k):
    """Whether a store of w bytes at imm (None: a register offset) through a register holding set v may write the word
    at sp + k: a register offset from the least offset up; an offset not read from the least byte it may reach up (A5)."""
    lo = stack_low(v)
    return k + 4 > lo if imm is None else k + 4 > lo + imm if None in v else \
        any(x + imm < k + 4 and k < x + imm + w for x in v if isinstance(x, int))

def stack_moved(v, k):
    """A set moved by k bytes (None: by an amount not read). A move down of an offset not read makes its low -inf, so a
    loop that walks a copy down ends the pass."""
    if k is None: return stack_set({None} | (v & {NOCOPY})) if v else v
    return stack_set({x + k if isinstance(x, int) else ("low", x[1] + k if k >= 0 else float("-inf"))
                      if isinstance(x, tuple) else x for x in v})

def stack_join(a, b):
    """stack_pass's join: each location may hold what either holds; one that a side lacks holds no copy on that path
    (A1: the union kept the offset and lost that)."""
    return {k: stack_set(a.get(k, frozenset({NOCOPY})) | b.get(k, frozenset({NOCOPY}))) for k in a.keys() | b.keys()}

def stack_reach(s):
    """A5: the least offset from sp a call made in pass state s may reach (inf when none): the least of the copies it
    may read — in r0-r3, any that left the function's registers before ("esc": passed to an earlier call, stored to
    memory the pass does not follow) — and of any copy held in a slot at or above that offset (a callee given the slot
    reads it)."""
    lo = min([stack_low(s[x]) for x in ("esc", "r0", "r1", "r2", "r3") if s.get(x)], default=float("inf"))
    while lo < float("inf"):
        m = min([lo] + [stack_low(v) for k, v in s.items() if isinstance(k, tuple) and (not isinstance(k[1], int) or k[1] + 4 > lo)])
        if m == lo: break
        lo = m
    return lo

class Flow:
    """One function of the build as llvm-objdump lists it, with each instruction's predecessors: the fallthrough
    (none after an unconditional b, bx, a pop or ldm of pc, a load of pc), the branches inside the function, and an
    IT block's instructions marked conditional (a conditional write may or may not happen; a conditional return
    falls through). Calls return. Read by `values` and `exclusive_shape` (C1-R5 A-S2)."""
    LIMIT = 200000                          # search steps per question; past it the answer is "unknown" (a FAIL)
    def __init__(self, name, insns, literal=None):
        # C4 FXa: `literal(offset)`, the 32-bit word at an object offset (None outside the block), is given only by step 4's
        # second reader: there a word load at pc plus an immediate gives the literal-pool word as a constant; steps 7 and 8
        # build Flow without it and read such a load as "a literal", as before
        self.literal = literal
        self.name, self.insns, n = name, insns, len(insns)
        self.pred, self.cond, self.core = [[] for _ in range(n)], [False] * n, []
        self.at = {a: i for i, (a, _, _) in enumerate(insns)}
        self.memo, self.target, self.open = {}, [None] * n, set()
        # C2 F0: `jumps`, the table branches and other computed writes of pc, whose targets get no edge (limit 1:
        # masked_check FAILS them); `stack_addr`, whether the function puts sp plus an offset in another register (limit
        # 3: only then is the forward pass run). C2 F0b, A5: what a call may reach is read from the pass (call_reach),
        # no longer from the lowest such offset in the text, which a copy moved down afterwards gets below
        self.jumps, self.stack_addr, self.reach_at = [], False, {}
        left = 0
        for i, (a, mn, ops) in enumerate(insns):
            b = re.sub(r"\.(w|n)$", "", mn)
            if left: self.cond[i], left = True, left - 1
            m = re.fullmatch(r"it([te]{0,3})", b)
            if m: left = 1 + len(m.group(1))
            core = re.sub(COND + r"$", "", b) if self.cond[i] else b
            self.core.append(core)
            o = [x.strip() for x in ops.split(",")]
            if len(o) > 1 and o[0] != "sp" and "sp" in o[1:]: self.stack_addr = True
            if re.fullmatch(r"tb[bh]", core) or (o[0] == "pc" and not re.match(r"(cmp|cmn|tst|teq)", core) and
                                                  not re.fullmatch(r"pc,\[sp\],#(0x[0-9a-f]+|\d+)", ops.replace(" ", ""))) or \
                    (core.startswith("ldm") and o[0].rstrip("!") != "sp" and re.search(r"\bpc\b", ops)):
                self.jumps.append(i)
            t = branch_target(mn, ops)
            if t and not IS_CALL.match(b) and t[1] == name and t[0] in self.at:
                self.target[i] = self.at[t[0]]
                self.pred[self.at[t[0]]].append(i)
            ends = not self.cond[i] and (b in ("b", "bx", "udf", "bkpt") or self.jumps[-1:] == [i] or
                                         (b.startswith(("pop", "ldm")) and re.search(r"\bpc\b", ops) is not None) or
                                         (b.startswith("ldr") and ops.startswith("pc")))
            if not ends and i + 1 < n: self.pred[i + 1].append(i)
        self.sp_in = self.stack_pass() if self.stack_addr else None

    def effect(self, i, loc):
        """How instruction i writes `loc` (a register, or ("slot", k): the stack word at sp + k): None when it does
        not; ("copy", src, k): loc = src + k; ("root",): a base pointer; ("const", k); ("movt", hi): the high half
        written, the low half kept; ("saved", i): BASEPRI read by an mrs; ("other", why): not an address off a
        struct's base; ("index", why): a base plus a register; ("unknown", why)."""
        a, mn, ops = self.insns[i]
        c = self.core[i]
        o = [x.strip() for x in ops.split(",")]
        where = f"0x{a:x} {mn} {ops}"
        mem = MEM.search(ops)
        if isinstance(loc, tuple):
            # a stack slot, sp + loc[1]: written by a store to [sp, #k]. C2 F0, limit 3: every other way to reach it
            # writes it "unknown" (marked "stack": step 8 counts the call arguments these leave unread) — sp moves (a
            # return, a load or pop of pc, writes nothing on the path that goes on); a store at a register offset from
            # sp; a store through a register that may hold sp plus an offset and covers the slot (read exactly only
            # when it is one `str` through a register that holds one offset on every path: A1; a register offset
            # covers the slots from its least offset up; an offset not read, those from its least byte up: A5); and a
            # call or an svc (A8) that may reach the slot (call_reach: A5). Which registers hold a copy of sp is
            # stack_pass's answer (sp_in): one laundered through memory or a callee is not read
            k = loc[1]
            if c.startswith(("pop", "ldm", "ldr")) and re.search(r"\bpc\b", ops.split("[")[0]): return None
            if self.sp_delta(i) != 0: return ("unknown", f"{where}: sp moves", "stack")
            if CALL_OR_SVC.match(c):
                return ("unknown", f"{where}: a call that may reach the slot (a stack address it can read lies at or "
                        "below it)", "stack") if self.stack_addr and k + 4 > self.call_reach(i) else None
            s = store_at(self, i)
            if s is None: return None
            b0, imm, w = s
            if b0 == "sp":
                if imm is None: return ("unknown", f"{where}: a store at a register offset from sp", "stack")
                if c in ("str", "strd") and imm == k: return ("copy", o[0], 0)
                if c == "strd" and imm + 4 == k: return ("copy", o[1], 0)
                return ("unknown", f"{where}: a part of the slot", "stack") if imm < k + 4 and k < imm + w else None
            sb = self.sp_in[i].get(b0) if self.stack_addr else None
            if not sb: return None
            if c == "str" and imm is not None and sb == {k - imm}: return ("copy", o[0], 0)
            return ("unknown", f"{where}: a store through a copy of sp", "stack") if stack_covers(sb, imm, w, k) else None
        if IS_CALL.match(c):
            if loc not in CALL_CLOBBERED: return None
            return ("root",) if loc == "r0" else ("unknown", f"{where}: the call writes {loc}")
        if "<reloc" in ops:                                    # C1-R6 A6-2 (b): a fixup's part, not a constant
            return ("other", f"{where}: a relocation") if o[0] == loc and not NO_DEST.match(c) else None
        # C2 F0, limit 4's class: a register written besides the first operand — an ldm or stm's base moved by its
        # writeback, the second of TWO_DEST's results (umull's RdHi), what an svc's handler leaves — which `values`
        # read straight past
        if c.startswith(("ldm", "stm")) and o[0] == loc + "!":
            return ("copy", loc, (-4 if c.endswith("db") else 4) * reglist(ops)[0])
        if TWO_DEST.match(c) and loc in o[:2]: return ("unknown", f"{where}: one of its two results")
        if c == "svc" and loc in CALL_CLOBBERED: return ("unknown", f"{where}: a supervisor call writes {loc}")
        if c.startswith(("pop", "ldm")):
            # C1-R6 note 5a: a pop or ldm that loads pc returns; it is a predecessor only as a conditional one (an IT
            # block's), and on the path that goes on it did not run: it writes nothing there
            if re.search(r"\bpc\b", ops): return None
            if not re.search(rf"[{{,]\s*{loc}\s*[,}}]", ops): return None
            if c.startswith("pop") or o[0].startswith("sp"): return ("unknown", f"{where}: restored")
            sb = self.sp_in[i].get(o[0].rstrip("!")) if self.stack_addr else None
            if sb:                                 # C2 F0b, A1's class: an ldm through a copy of sp reads its slots too
                regs = re.findall(r"\b(r\d+|lr)\b", ops.split("{")[1])
                if len(sb) == 1 and None not in sb:
                    return ("copy", ("slot", next(iter(sb)) + 4 * (regs.index(loc) - (len(regs) if c.endswith("db") else 0))), 0)
                return ("unknown", f"{where}: a load through a copy of sp", "stack")
            return ("root",)
        acc = ACCESS.match(c)
        if acc and mem:
            base = [x.strip() for x in mem.group(1).split(",")]
            wb = mem.group(2) == "!" or mem.group(3) is not None
            if wb and base[0] == loc:                          # writeback: the base moves by the immediate
                k = int(mem.group(3), 0) if mem.group(3) is not None else (int(base[1].lstrip("#"), 0) if len(base) > 1 else 0)
                return ("copy", loc, k)
            if acc.group(1) == "str":
                return ("other", "a status") if acc.group(2) and o[0] == loc else None
            dests = o[:2] if acc.group(3) == "d" else o[:1]
            if loc not in dests: return None
            if acc.group(2): return ("root",)                 # ldrex: a value loaded
            if base[0] == "pc":
                # C4 FXa: a word load at pc plus an immediate reads Align(pc, 4) + imm, pc being the load's address + 4
                k = 0 if len(base) == 1 else int(base[1][1:], 0) if base[1].startswith("#") else None
                if self.literal is None or acc.group(3) is not None or wb or k is None: return ("other", "a literal")
                w = self.literal(((a + 4) & ~3) + k)
                return ("const", w & 0xFFFFFFFF) if w is not None else ("other", "a literal outside the block")
            imm = 0 if len(base) == 1 else int(base[1][1:], 0) if base[1].startswith("#") else None
            if base[0] == "sp" and not wb and acc.group(3) in (None, "d") and imm is not None:
                return ("copy", ("slot", imm + (4 if acc.group(3) == "d" and loc == o[1] else 0)), 0)
            if base[0] == "sp": return ("unknown", f"{where}: from the stack", "stack")
            sb = self.sp_in[i].get(base[0]) if self.stack_addr else None
            if sb:                                             # C2 F0, limit 3's reader: a load through a copy of sp
                if acc.group(3) is None and imm is not None and len(sb) == 1 and None not in sb:   # A1: not NOCOPY
                    return ("copy", ("slot", next(iter(sb)) + imm), 0)
                return ("unknown", f"{where}: a load through a copy of sp", "stack")
            return ("root",)
        if not o or o[0] != loc or NO_DEST.match(c): return None
        if c in ("mov", "movs") and len(o) == 2:
            if o[1] == "sp": return ("stack", 0)                # C2 F0, limit 3: sp plus an offset, followed
            if re.fullmatch(r"r\d+|lr", o[1]): return ("copy", o[1], 0)
        if c in ("mov", "movs", "movw") and len(o) == 2 and o[1].startswith("#"): return ("const", int(o[1].lstrip("#"), 0) & 0xFFFFFFFF)
        if c in ("mvn", "mvns") and len(o) == 2 and o[1].startswith("#"): return ("const", ~int(o[1].lstrip("#"), 0) & 0xFFFFFFFF)
        # C1-R6 A6-2 (a): movt keeps the low half, so `values` combines it with what the register held before
        if c == "movt" and len(o) == 2 and o[1].startswith("#"): return ("movt", int(o[1].lstrip("#"), 0) & 0xFFFF)
        if c == "mrs" and o[1:] == ["basepri"]: return ("saved", i)     # step 8: the value a restore must write back
        if c in ("movt", "adr"): return ("other", "a constant")
        if c in ("add", "adds", "addw", "sub", "subs", "subw"):
            sign = -1 if c.startswith("sub") else 1
            if len(o) == 3 and o[2].startswith("#"):
                if o[1] == "sp": return ("stack", sign * int(o[2].lstrip("#"), 0))
                if o[1] == "pc": return ("other", "pc-relative")
                return ("copy", o[1], sign * int(o[2].lstrip("#"), 0))
            if len(o) == 2 and o[1].startswith("#"): return ("copy", loc, sign * int(o[1].lstrip("#"), 0))
            if "sp" in o[1:]: return ("stack", None)          # sp plus a register: an offset not read
            if "pc" in o[1:]: return ("other", "pc-relative")
            return self.index(i, o, where)
        if c in ("mla", "mls"): return self.index(i, o, where)
        return ("unknown", where)

    def index(self, i, o, where):
        """A base plus a register at instruction i: ("index", why); C2 F0, limit 3: sp plus an offset not read
        ("stack", None) when an operand may hold a copy of sp."""
        return ("stack", None) if self.stack_addr and any(self.sp_in[i].get(r) for r in o) else ("index", where)

    def sp_delta(self, i):
        """C2 F0b, A4: how instruction i moves sp: 0 when it does not; the bytes it adds when that is read (a push or
        pop, an stm or ldm with writeback on sp, a load or store with writeback on sp, an add or sub of an immediate);
        None for any other write of sp (a vpush or vpop, a move from a register)."""
        c, ops = self.core[i], self.insns[i][2]
        o, mem = [x.strip() for x in ops.split(",")], MEM.search(ops)
        if c in ("push", "pop"): return (4 if c == "pop" else -4) * reglist(ops)[0]
        if c in ("vpush", "vpop"): return None
        if o[0] == "sp!" and c.startswith(("stm", "ldm")): return (-4 if c.endswith("db") else 4) * reglist(ops)[0]
        if mem and mem.group(1).split(",")[0].strip() == "sp" and (mem.group(2) or mem.group(3)):
            parts = [x.strip() for x in mem.group(1).split(",")]
            return int(mem.group(3), 0) if mem.group(3) is not None else \
                int(parts[1][1:], 0) if len(parts) > 1 and parts[1].startswith("#") else None
        if o[0] in ("sp", "sp!") and not re.match(r"(cmp|cmn|tst|teq)", c):
            ok = re.fullmatch(r"(add|sub)w?", c) and o[-1].startswith("#") and (len(o) == 2 or o[1] == "sp")
            return (-1 if c.startswith("sub") else 1) * int(o[-1][1:], 0) if ok else None
        return 0

    def call_reach(self, i):
        """C2 F0b, A5: the least offset from sp the call (or svc) at i may reach, inf when none (stack_reach)."""
        if i not in self.reach_at: self.reach_at[i] = stack_reach(self.sp_in[i]) if self.stack_addr else float("inf")
        return self.reach_at[i]

    def stack_pass(self):
        """C2 F0, limit 3: before each instruction, the registers and slots ("slot", k) that may hold sp plus an offset
        the function made itself (the set's form: stack_set), by a forward pass over the flow to its fixed point
        ("slot", None: any slot; "esc": the copies a callee may still reach, A5). A value loaded from memory other than
        a slot, or returned by a call, is taken to be none: a copy of sp laundered through memory or a callee is not
        read — a load through it reads as a base pointer, and a store through it is no write of the slot it hits, so a
        reload of that slot gives the older value (C2 F0b, A6: costed, not taken — reading a slot a call may reach as a
        possible copy fails today's tree once, as the focused read's blunt reading of A5 does)."""
        succ = [[] for _ in self.insns]
        for j, ps in enumerate(self.pred):
            for p in ps: succ[p].append(j)
        st, work = [None] * len(self.insns), [0]
        st[0] = {}
        while work:
            i = work.pop()
            out = self.stack_step(i, st[i])
            if self.cond[i]: out = stack_join(st[i], out)
            for j in succ[i]:
                new = out if st[j] is None else stack_join(st[j], out)
                if new != st[j]: st[j] = new; work.append(j)
        return [x or {} for x in st]

    def stack_step(self, i, st):
        """stack_pass's state after instruction i, from `st` before it. C2 F0b: a store or load at sp (a push, a pop,
        a writeback on sp included) is read in the frame before sp moves, then every copy moves with sp (A4)."""
        c, ops = self.core[i], self.insns[i][2]
        o, new, mem, s = [x.strip() for x in ops.split(",")], dict(st), MEM.search(ops), store_at(self, i)
        S = lambda r: st.get(r, frozenset())
        def put(loc, v):
            v = stack_set(v)
            if v: new[loc] = v
            else: new.pop(loc, None)
        named = lambda text: re.findall(r"\b(r\d+|lr)\b", text)
        exact = lambda b, imm: b and len(b) == 1 and None not in b and imm is not None       # A1: not NOCOPY
        # a load through a copy that is not one offset may read any slot, or memory off the stack: maybe no copy (A1)
        slots = stack_set(frozenset({NOCOPY}).union(*[v for k, v in st.items() if isinstance(k, tuple)]))
        slot = lambda k: S(("slot", k)) | S(("slot", None))
        if c.startswith(("pop", "ldm", "ldr")) and re.search(r"\bpc\b", ops.split("[")[0]): return new   # a return
        d = self.sp_delta(i)
        if c == "push": s = ("sp", d, -d)
        if CALL_OR_SVC.match(c):
            lo = stack_reach(st)
            for r in CALL_CLOBBERED: new.pop(r, None)
            if lo < float("inf"): put("esc", {None, ("low", lo)})   # A5: what it reaches stays reachable by later calls
        elif s is not None:
            b0, imm, w = s
            vals = named(ops) if c == "push" else named(ops.split("{")[1]) if c.startswith("stm") else \
                o[1:3] if c == "strexd" else o[1:2] if c.startswith("strex") else o[:2] if c == "strd" else o[:1]
            base, held = ({0} if b0 == "sp" else S(b0)), stack_set(frozenset().union(*[S(r) for r in vals]))
            if exact(base, imm) and w >= 4:      # word stores through one offset: the slots are what they hold
                for n, r in enumerate(vals): put(("slot", min(base) + imm + 4 * n), S(r))
            elif base:                           # A1: any other store may write a slot it covers, or not: what the slot
                for k in [k for k in new if isinstance(k, tuple) and isinstance(k[1], int) and stack_covers(base, imm, w, k[1])]:
                    put(k, new[k] | held | {NOCOPY})            # held, and what it now holds, are both kept
                if held and not exact(base, imm): put(("slot", None), S(("slot", None)) | held)
            if held and b0 != "sp" and (not base or NOCOPY in base):        # A5: stored to memory the pass does not read
                put("esc", {None, ("low", stack_low(S("esc") | held))})
            if c.startswith("strex"): new.pop(o[0], None)
            if b0 != "sp" and c.startswith("stm") and o[0].endswith("!"):
                put(b0, stack_moved(S(b0), (-4 if c.endswith("db") else 4) * len(vals)))
            elif b0 != "sp" and mem and (mem.group(2) or mem.group(3)):
                put(b0, stack_moved(S(b0), int(mem.group(3), 0) if mem.group(3) else imm))
        elif c.startswith(("ldm", "pop")):
            regs, b0 = named(ops.split("{")[1]), "sp" if c == "pop" else o[0].rstrip("!")
            base = {0} if b0 == "sp" else S(b0)
            at = min(base) - (4 * len(regs) if c.endswith("db") else 0) if exact(base, 0) else None
            for n, r in enumerate(regs): put(r, () if not base else slots if at is None else slot(at + 4 * n))
            if b0 != "sp" and o[0].endswith("!"): put(b0, stack_moved(S(b0), (-4 if c.endswith("db") else 4) * len(regs)))
        elif ACCESS.match(c) and mem:
            acc, parts = ACCESS.match(c), [x.strip() for x in mem.group(1).split(",")]
            imm = 0 if len(parts) == 1 else int(parts[1][1:], 0) if parts[1].startswith("#") else None
            base = {0} if parts[0] == "sp" else S(parts[0])
            for n, r in enumerate(o[:2] if acc.group(3) == "d" else o[:1]):
                put(r, () if not base or acc.group(2) or acc.group(3) not in (None, "d") else
                    slot(min(base) + imm + 4 * n) if exact(base, imm) else slots)
            if parts[0] != "sp" and (mem.group(2) or mem.group(3)):
                put(parts[0], stack_moved(S(parts[0]), int(mem.group(3), 0) if mem.group(3) else imm))
        elif TWO_DEST.match(c):
            for r in o[:2]: put(r, {None} if any(S(x) for x in named(", ".join(o[2:]))) else ())
        elif o and re.fullmatch(r"r\d+|lr", o[0]) and not NO_DEST.match(c):
            k = int(o[-1][1:], 0) * (-1 if c.startswith("sub") else 1) if o[-1].startswith("#") and re.match(r"(add|sub)", c) else None
            terms = [{0} if t == "sp" else S(t) for t in (o[:2] if len(o) == 2 else o[1:3])]
            cp = terms[0] if not terms[1] else terms[1] if not terms[0] and len(o) < 4 else None   # a shifted one is
            if c in ("mov", "movs") and o[1:] == ["sp"]: put(o[0], {0})                          # no copy's base
            elif k is not None and len(o) <= 3: put(o[0], stack_moved({0} if o[-2] == "sp" else S(o[-2]), k))
            elif c in ("mov", "movs") and len(o) == 2 and re.fullmatch(r"r\d+|lr", o[1]): put(o[0], S(o[1]))
            elif c in ("add", "adds") and 2 <= len(o) <= 4 and cp:
                # A5: a copy plus a register, an index into the object it points at, read as not below it
                put(o[0], {None, ("low", stack_low(cp))} | (cp & {NOCOPY}))
            else:                                    # any other result: no copy of sp unless an operand may be one
                src = named(", ".join(o[1:])) + (o[:1] if len(o) == 2 and re.match(r"(add|sub|adc|sbc|and|orr|orn|eor|bic|mul|lsl|lsr|asr|ror)", c) else [])
                put(o[0], {None} if "sp" in o[1:] or any(S(x) for x in src) else ())
        if d:                                    # A4: sp moved by d (None: not read): every copy moves with it; a slot
            moved = stack_set(frozenset().union(*[v for k, v in new.items() if isinstance(k, tuple)]))   # is another
            new = {k: stack_moved(v, None if d is None else -d) for k, v in new.items() if not isinstance(k, tuple)}  # word now
            if moved: new[("slot", None)] = stack_moved(moved, None if d is None else -d)
            new = {k: v for k, v in new.items() if v}
        return new

    def values(self, i, loc, delta=0):
        """What `loc` holds, plus delta, just before instruction i, along every path back: a set of ("off", d) — a
        base pointer plus d —, ("const", k), ("saved", j) — BASEPRI as the mrs at j read it —, ("other", why),
        ("index", why), ("stack", k) — sp plus k, None when not read (C2 F0) —, ("unknown", why)."""
        key0 = (i, loc)
        if key0 in self.open: return {("unknown", "a movt inside a loop")}
        if key0 not in self.memo:
            self.open.add(key0)
            out, seen, work, steps = set(), {}, [(i, loc, 0)], 0
            while work:
                j, l, d = work.pop()
                # C2 F0b, A2: up to 8 offsets per point (two paths that meet with different offsets are both read; it
                # was one, the other read as an index, which of them by the layout); past 8, a value that changes
                # around a loop
                s = seen.setdefault((j, l), set())
                if d in s: continue
                if len(s) >= 8: out.add(("index", "a value that changes around a loop")); continue
                s.add(d)
                steps += 1
                if steps > self.LIMIT: out.add(("unknown", "the walk was cut")); break
                if j == 0:                                    # the function's entry: an argument
                    out.add(("unknown", "a stack slot read before any store", "stack") if isinstance(l, tuple) else ("off", d))
                elif not self.pred[j] and self.jumps:         # C2 F0, limit 1: maybe a computed jump's target
                    out.add(("unknown", f"0x{self.insns[j][0]:x} has no predecessor read, and the function has a computed jump"))
                for p in self.pred[j]:
                    e = self.effect(p, l)
                    if e is None or self.cond[p]: work.append((p, l, d))   # not written, or only when its condition holds
                    if e is None: continue
                    if e[0] == "copy": work.append((p, e[1], d + e[2]))
                    elif e[0] == "root": out.add(("off", d))
                    elif e[0] == "const": out.add(("const", (e[1] + d) & 0xFFFFFFFF))
                    elif e[0] == "stack": out.add(("stack", None if e[1] is None else e[1] + d))
                    elif e[0] == "movt":
                        out |= {("const", ((v[1] & 0xFFFF | e[1] << 16) + d) & 0xFFFFFFFF) if v[0] == "const"
                                else ("other", "a constant") for v in self.values(p, l)}
                    else: out.add(e)
            self.memo[key0] = frozenset(out)
            self.open.discard(key0)
        return {(("off", v[1] + delta) if v[0] == "off" else ("const", (v[1] + delta) & 0xFFFFFFFF) if v[0] == "const"
                 else ("stack", v[1] + delta) if v[0] == "stack" and v[1] is not None else v) for v in self.memo[key0]}

    def origins(self, i, loc):
        """The instructions whose write `loc` holds just before i, along every path back through moves and stack
        spills (a copy with no offset): a set of indexes, with "entry" for a path that reaches the function's entry
        (C1-R6 note 5e)."""
        out, seen, work = set(), set(), [(i, loc)]
        while work:
            j, l = work.pop()
            if (j, l) in seen: continue
            seen.add((j, l))
            if j == 0: out.add("entry")
            for p in self.pred[j]:
                e = self.effect(p, l)
                if e is None or self.cond[p]: work.append((p, l))
                if e is None: continue
                if e[0] == "copy" and e[2] == 0: work.append((p, e[1]))
                else: out.add(p)
        return out

    def released(self, i):
        """On every path back from instruction i, a pop of lr (and not of pc) comes before any push and before the
        function's entry: i runs with the frame released (C1-R6 A6-2's class: the hook's tail call)."""
        seen, work = set(), [i]
        while work:
            j = work.pop()
            if j == 0: return False
            for p in self.pred[j]:
                if p in seen: continue
                seen.add(p)
                c, ops = self.core[p], self.insns[p][2]
                if c.startswith("pop") and re.search(r"\blr\b", ops) and not re.search(r"\bpc\b", ops) and not self.cond[p]:
                    continue
                if c.startswith("push") or (c.startswith("stmdb") and ops.replace(" ", "").startswith("sp!")): return False
                work.append(p)
        return True

# C4 FXa (decisions D18, D33; FR1-b.md point 4): step 4's second reader. openCFW's audit sees only the adjacent movw/movt ->
# bx|blx triple through one register, and clang splits most pairs or hoists one constant and reaches its neighbours by an
# add or sub of an offset: on C4's head 140 of the 166 constant branches (104 split pairs, 36 offsets), the PULSE post among them (0x007ACC96 movw r1, #0x3ff7 · mov r0, r7 · movt r1, #0x47 · 0x007ACCA0 blx r1; Damage
# FIRMWARE.md §8.6). This reader takes every bx/blx through a register (a return, `bx lr`, aside) and reads with Flow,
# along every path, the constants the register may hold there: a movw/movt pair whatever lies between them (an
# instruction between them that writes the register is read as that write — the pair is never taken past it), a
# literal-pool word, a move or add of one. Each constant must ask for Thumb state (bit 0 set: this core has no ARM
# state, so an even target is a UsageFault, taken as a HardFault on the stock vector table) and lie in the stock main
# app's code: every constant the fork branches to is a stock entry (its own functions are reached by bl and b.w).
THUMB_FORMS = ("adjacent movw/movt", "split movw/movt", "literal-pool word", "constant plus offset")

def thumb_targets(fns, word, base=0):
    """[(function, run address, mnemonic, register, the constants it may hold there, form)] for every bx/blx through a
    register in parse_dis's `fns` but `bx lr`; `word(offset)` gives the block's 32-bit word at an object offset (None
    outside it), `base` the block's run address. The form is THUMB_FORMS' name of the writes the constant comes from."""
    out = []
    for f, insns in fns.items():
        fl = Flow(f, insns, literal=word)
        for i, (a, mn, ops) in enumerate(insns):
            reg = ops.split(",")[0].strip()
            if fl.core[i] not in ("bx", "blx") or not re.fullmatch(r"r\d+|lr", reg) or (fl.core[i] == "bx" and reg == "lr"):
                continue
            ks = sorted({v[1] for v in fl.values(i, reg) if v[0] == "const"})
            org = {p for p in fl.origins(i, reg) if p != "entry"}
            same = lambda j: j >= 0 and insns[j][2].split(",")[0].strip() == reg and not fl.cond[j]
            form = ("literal-pool word" if any(fl.core[p].startswith("ldr") and "[pc" in insns[p][2] for p in org) else
                    "adjacent movw/movt" if org == {i - 1} and fl.core[i - 1] == "movt" and fl.core[i - 2] == "movw"
                    and same(i - 1) and same(i - 2) and not fl.cond[i] and fl.origins(i - 1, reg) == {i - 2} else
                    "split movw/movt" if any(fl.core[p] == "movt" for p in org) else "constant plus offset")
            out.append((f, base + a, mn, reg, ks, form))
    return out

def thumb_audit(rows, lo, hi):
    """(every (function, address, mnemonic, register, constant, form) a branch of thumb_targets' rows may go to, the
    problems): a constant with bit 0 clear, or one whose address lies outside [lo, hi), the stock main app's code."""
    hits = [(f, a, mn, reg, k, form) for f, a, mn, reg, ks, form in rows for k in ks]
    bad = [f"0x{a:08x} {f}: {mn} {reg} -> 0x{k:08x} ({form}): " +
           ("bit 0 clear, it asks for ARM state, which this core does not have (a fault at run time)" if not k & 1 else
            f"outside the stock main app's code 0x{lo:08x}..0x{hi:08x}")
           for f, a, mn, reg, k, form in hits if not k & 1 or not lo <= (k & ~1) < hi]
    return hits, bad

def arg_live(flows, f, reg, onpath=()):
    """C1-R6 A6-1: whether `reg` (r0-r3) is an argument of the object's function f — on some path from its entry an
    instruction may read it before one writes it. Over-approximated: an instruction that names it reads it, unless its
    one mention is the register it writes (movt, bfc and bfi keep part of it: they read it); a return reads r0 and r1;
    a call reads it when its callee does, always through a register. True for a function the object does not hold."""
    fl = flows.get(f)
    if fl is None or f in onpath or not fl.insns: return True
    succ = [[] for _ in fl.insns]
    for j, ps in enumerate(fl.pred):
        for p in ps: succ[p].append(j)
    seen, work, k = set(), [0], int(reg[1:])
    while work:
        j = work.pop()
        if j in seen: continue
        seen.add(j)
        c, ops, ck = fl.core[j], fl.insns[j][2], call_kind(fl.insns, j, f)
        if j in fl.jumps or c == "svc": return True       # C2 F0, limit 1: where it goes is not read (F0b, A8: an svc's)
        if ck is not None and (ck[0] != "direct" or arg_live(flows, ck[1], reg, onpath + (f,))): return True
        writes = ck is not None or fl.effect(j, reg) is not None
        if ck is None and k < 2 and (c == "bx" or c in ("pop", "ldm") and re.search(r"\bpc\b", ops)): return True
        named = sum(1 for a, b, one in re.findall(r"\br(\d+)\s*-\s*r(\d+)\b|\b(r\d+)\b", ops)
                    if (one == reg if one else int(a) <= k <= int(b)))
        if ck is None and named > (1 if writes and c not in ("movt", "bfc", "bfi") else 0): return True
        if not (writes and not fl.cond[j]): work += succ[j]
    return False

def store_at(fl, i):
    """(base register, offset — None for a register offset —, bytes) of instruction i of Flow fl when it is a store
    (str, strb, strh, strd, strex*, and since C2 F0 a store-multiple: 4 B per register up from its base, or down for
    stmdb), else None."""
    c, ops = fl.core[i], fl.insns[i][2]
    if c.startswith("stm"):
        n = reglist(ops)[0]
        return ops.split(",")[0].strip().rstrip("!"), (-4 * n if c.endswith("db") else 0), 4 * n
    m, mem = ACCESS.match(c), MEM.search(ops)
    if not m or m.group(1) != "str" or not mem: return None
    parts = [x.strip() for x in mem.group(1).split(",")]
    return parts[0], 0 if len(parts) == 1 else int(parts[1][1:], 0) if parts[1].startswith("#") else None, WIDTH[m.group(3)]

def word_access(fl, i, off, size):
    """("load" | "store", exclusive, "word" | "unresolved", base register) when instruction i of Flow fl reads or
    writes bytes that overlap [off, off + size) of a struct its base register points at ("word"), or when it is an
    access through a register the walk cannot read on some path (it may be the word: "unresolved") of the word's own
    width at offset 0 (a pointer to the word; C1-R5 A-S2) or over the word's own offset (a pointer to the context; C2
    F0, limit 2; since C2 F0b also through a base read as anything but the struct's: an index, a constant, the stack);
    else None. A register offset ([rN, rM]) is an element of an array, not a field (the step checks the
    word's offset fits an immediate). A store-multiple is read too (C2 F0, limit 2's class)."""
    m, mem = ACCESS.match(fl.core[i]), MEM.search(fl.insns[i][2])
    s = store_at(fl, i)
    if s is not None: (base, imm, w), kind, ex = s, "store", bool(m and m.group(2))
    elif m and mem:
        parts = [x.strip() for x in mem.group(1).split(",")]
        base, imm, w, kind, ex = parts[0], 0 if len(parts) == 1 else int(parts[1][1:], 0) if parts[1].startswith("#") \
            else None, WIDTH[m.group(3)], "load", bool(m.group(2))
    else: return None
    if base in ("sp", "pc") or imm is None: return None
    vals = fl.values(i, base, imm)
    if any(v[0] == "off" and v[1] < off + size and off < v[1] + w for v in vals): return (kind, ex, "word", base)
    # C2 F0b, limit 2's class: over the word's own offset, a base read as anything but the struct's (an index, a
    # constant, the stack, another value) is unread as an unknown one is
    if any(v[0] == "unknown" for v in vals) and w == size and imm == 0 or \
            any(v[0] != "off" for v in vals) and imm < off + size and off < imm + w:
        return (kind, ex, "unresolved", base)
    return None

def exclusive_shape(fl, i, off, size, want, base=0):
    """C1-R5 A-S2 (c): the exclusive store at i is a compare-exchange's. Along every path back from it (at most 64
    paths of 64 instructions), the nearest ldrex of the word, with no other exclusive store and no call between;
    on the path the ldrex's register is tested against an immediate (cmp rV, #k; or cbz / cbnz rV for 0) before it
    is written again, and the path leaves the test on its EQUAL side; k is IDLE or ACTIVE (`want`: {k: the value a
    store after that test must write}) and the register the store writes holds that value on every path. Returns
    the problems ([] = the shape holds); addresses are printed at run address base + offset."""
    probs, paths, stack = [], [], [[i]]
    while stack:
        path = stack.pop()
        j = path[-1]
        if j != i:
            c = fl.core[j]
            x = word_access(fl, j, off, size) if c.startswith("ldrex") else None
            if x and x[2] == "word": paths.append(path); continue
            if c.startswith("strex") or CALL_OR_SVC.match(c):                  # C2 F0b, A8: an svc is a call
                probs.append(f"0x{base + fl.insns[j][0]:08x} {fl.insns[j][1]} comes before any ldrex of the word on a path"); continue
        if len(path) > 64 or not fl.pred[j]:
            probs.append(f"no ldrex of the word within 64 instructions on a path back from 0x{base + fl.insns[i][0]:08x}"); continue
        for p in fl.pred[j]:
            if p not in path: stack.append(path + [p])
        if len(paths) + len(stack) > 64:
            probs.append("more than 64 paths back: the shape is not read"); break
    o = [x.strip() for x in fl.insns[i][2].split(",")]
    stored = fl.values(i, o[1])
    for path in paths:
        fwd = path[::-1]                                         # ldrex ... store
        rv = [x.strip() for x in fl.insns[fwd[0]][2].split(",")][0]
        k = side = None
        for n, j in enumerate(fwd[1:-1], 1):
            c, ops = fl.core[j], fl.insns[j][2]
            q = [x.strip() for x in ops.split(",")]
            if k is None:
                if c in ("cbz", "cbnz") and q[0] == rv:
                    k, taken = 0, fl.target[j] == fwd[n + 1] and fwd[n + 1] != j + 1
                    side = taken == (c == "cbz")
                    break
                if c == "cmp" and len(q) == 2 and q[0] == rv and q[1].startswith("#"):
                    k = int(q[1].lstrip("#"), 0); continue
                if fl.effect(j, rv) is not None: break
            elif re.fullmatch(r"b(eq|ne)", c) and not fl.cond[j]:
                taken = fl.target[j] == fwd[n + 1] and fwd[n + 1] != j + 1
                side = taken == (c == "beq")
                break
            elif c.startswith(("cmp", "cmn", "tst", "teq", "it")) or c.startswith("b") and fl.target[j] is not None:
                break                                            # the flags change, or a branch on another test
        where = f"the path 0x{base + fl.insns[fwd[0]][0]:08x} .. 0x{base + fl.insns[i][0]:08x}"
        if k is None or side is None: probs.append(f"{where}: the loaded value is not tested against an immediate before the store")
        elif not side: probs.append(f"{where}: the store runs when the loaded value differs from {k}")
        elif k not in want: probs.append(f"{where}: the loaded value is compared with {k}, neither IDLE nor ACTIVE")
        elif stored != {("const", want[k])}: probs.append(f"{where}: compared with {k}, the store writes "
                                                         f"{sorted(map(str, stored))}, not {want[k]}")
    return probs

def store_offsets(fl, i):
    """C2 F2: the offsets from a struct's base pointer the store at i reaches, its base register read along every path,
    and an `add rD, rN, rM` with rN the base pointer and rM one constant on every path folded to that constant (step 8's
    own reading takes such a base as an index, F0b's limit 7, and is not changed: this serves the release-point check
    only, which is a check that a store IS made, so a base it cannot read only makes it FAIL)."""
    s = store_at(fl, i)
    if s is None or s[1] is None or s[0] in ("sp", "pc"): return set()
    base, imm = s[0], s[1]
    out = {v[1] for v in fl.values(i, base, imm) if v[0] == "off"}
    for o in fl.origins(i, base):
        if not isinstance(o, int): continue
        q = [x.strip() for x in fl.insns[o][2].split(",")]
        if fl.core[o] in ("add", "adds") and len(q) == 3 and re.fullmatch(r"r\d+|lr", q[2] or "") and \
                fl.values(o, q[1]) == {("off", 0)} and call_constant(fl, o, q[2]) is not None:
            out.add(call_constant(fl, o, q[2]) + imm)
    return out

def masked_check(b, r):
    dis = parse_dis(b["dis"])
    flows = {f: Flow(f, insns) for f, insns in dis.items()}
    base = b["base"]
    found = 0
    busy = b.get("busy")
    sections = {}                                        # function -> [(i0, i1)] of its masked sections
    # C1-R6 note 5c: every direct branch and call in the object, (function, address, target), to find one that enters a
    # section from outside it
    jumps = [(g, a, t[0]) for g, gi in dis.items() for a, mn, ops in gi for t in [branch_target(mn, ops)] if t]
    for f, insns in dis.items():
        msr = [i for i, (_, mn, ops) in enumerate(insns) if mn.startswith("msr") and "basepri" in ops]
        if not msr: continue
        found += 1
        lo, hi = insns[0][0], insns[-1][0]
        print(f"    {f} (run 0x{base + lo:08x}):")
        for a, mn, ops in insns:
            ops = re.sub(r"0x([0-9a-f]+)(?=\s*<)", lambda m: f"0x{base + int(m.group(1), 16):08x}", ops)
            print(f"      {base + a:08x}  {mn:10s} {ops}")
        if len(msr) % 2:
            r.check(f"{f}: every BASEPRI raise has its restore", False, f"{len(msr)} msr basepri"); continue
        for k in range(0, len(msr), 2):
            i0, i1 = msr[k], msr[k + 1]
            a0, a1 = insns[i0][0], insns[i1][0]
            inside = insns[i0 + 1:i1]
            bad, tests, loads, stores = [], 0, 0, 0
            for a, mn, ops in inside:
                t = branch_target(mn, ops)
                if mn.startswith(("bl", "blx", "svc", "bkpt", "udf")) and not mn.startswith(("ble", "blt", "bls", "blo")):
                    bad.append(f"{base + a:08x} {mn} {ops} (a call)")
                elif mn.startswith("bx") or (mn.startswith("pop") and "pc" in ops) or \
                        (mn.startswith("ldr") and ops.startswith("pc")) or mn.startswith(("tbb", "tbh")):
                    bad.append(f"{base + a:08x} {mn} {ops} (leaves the function)")
                elif t is not None and not (a0 < t[0] <= a1):
                    bad.append(f"{base + a:08x} {mn} {ops} (leaves the section)")
                elif t is None and BRANCH.match(mn):
                    bad.append(f"{base + a:08x} {mn} {ops} (a branch whose target is not read)")
                if mn.startswith(("cmp", "cmn", "tst", "teq", "cbz", "cbnz", "it")): tests += 1
                if mn.startswith(("ldr", "ldrex")): loads += 1
                if mn.startswith(("str", "strex")): stores += 1
            # the raise sets 0x30 (ulPortRaiseBASEPRI's value, FUN_005FA0A4) and the restore writes back the
            # register an earlier `mrs rX, basepri` saved. C1-R6 A6-2's class: both read along every path back (Flow),
            # not as the nearest `mov rX, #imm` and any earlier mrs in code order
            fl = flows[f]
            rr = insns[i0][2].split(",")[-1].strip()
            sr = insns[i1][2].split(",")[-1].strip()
            val = fl.values(i0, rr)
            sv = fl.values(i1, sr)
            if val != {("const", 0x30)}:
                bad.append(f"the raise writes {rr} = {', '.join(sorted(hex(v[1]) if v[0] == 'const' else v[0] for v in val))} "
                           "on the paths into it, not 0x30 on every one")
            if not sv or any(v[0] != "saved" for v in sv) or sv != fl.values(i0, sr):
                bad.append(f"the restore writes {sr}, which is not, on every path, the BASEPRI an `mrs {sr}, basepri` "
                           "saved before the raise")
            r.check(f"{f}: the section 0x{base + a0:08x}..0x{base + a1:08x} ({len(inside)} instructions; raised to "
                    f"0x30, restored from the saved value) holds a test and a write ({tests} tests, {loads} loads, "
                    f"{stores} stores) and no call, return or branch out", not bad and tests > 0 and stores > 0,
                    "; ".join(bad) or "no test or no write inside: not a decision")
            # C1-R6 note 5c: "inside" below is the address range between the raise and the restore; that is the code
            # that runs raised only while nothing enters the range except through the raise
            entries = [f"0x{base + a:08x} ({g}) -> 0x{base + t:08x}" for g, a, t in jumps
                       if a0 < t <= a1 and not (g == f and a0 <= a < a1)]
            r.check(f"{f}: the section 0x{base + a0:08x}..0x{base + a1:08x} is entered only through its raise (no call or "
                    f"branch from outside it lands inside it; C1-R6 note 5c)", not entries,
                    "; ".join(entries) + " — code there would run without the raise, yet counts as inside the section")
            sections.setdefault(f, []).append((i0, i1))
            # C1-R2 A-N2: the decision is about the busy word — its load and its store lie inside this section
            if busy is not None:
                acc = [word_access(fl, i, *busy) for i in range(i0 + 1, i1)]
                wl = [base + insns[i0 + 1 + j][0] for j, x in enumerate(acc) if x and x[2] == "word" and x[0] == "load"]
                ws = [base + insns[i0 + 1 + j][0] for j, x in enumerate(acc) if x and x[2] == "word" and x[0] == "store"]
                r.check(f"{f}: the section loads and stores the busy word itself ({BUSY_FIELD}, offset 0x{busy[0]:x}, "
                        f"{busy[1]} B): {len(wl)} load(s) at " + (", ".join(f"0x{a:08x}" for a in wl) or "-") +
                        f"; {len(ws)} store(s) at " + (", ".join(f"0x{a:08x}" for a in ws) or "-"), bool(wl) and bool(ws),
                        "the section's test or write is not on the word: a read hoisted out of the section, or a store "
                        "to another byte, decides nothing about the word")
            # C2 F2 (§6.3 the empty table, §6.8; C2 F1 item 7): a release point's two C2 stores, `bind_live` and S, made
            # inside the section, beside its decision — the listing above shows them
            if f == BUSY_DECIDE and b.get("c2_fields"):
                got = {}
                for name, (off, size) in b["c2_fields"].items():
                    got[name] = [base + insns[j][0] for j in range(i0 + 1, i1)
                                 if store_at(fl, j) and any(off <= k < off + size for k in store_offsets(fl, j))]
                r.check(f"{f}: the section also stores C2's " + " and ".join(f"{n} (offset 0x{o:x}): {len(got[n])} at "
                        + (", ".join(f"0x{x:08x}" for x in got[n]) or "-") for n, (o, _) in b["c2_fields"].items())
                        + " (FIRMWARE.md §6.3: the table not live and S 0 at every release point)", all(got.values()),
                        "a release point that leaves the table live or S standing, or stores them outside the section")
    r.check(f"the build has its masked section ({found} function(s) hold `msr basepri`)", found >= 1)
    # C2 F0, limit 1: the walk follows a function's branches; a table branch's or another computed jump's targets get
    # no edge, so what runs there is read on no path — refused rather than read (the build has -fno-jump-tables)
    jumps = [f"{f} 0x{base + fl.insns[j][0]:08x} {fl.insns[j][1]} {fl.insns[j][2]}" for f, fl in flows.items() for j in fl.jumps]
    r.check(f"every jump in the object has its targets read: no table branch (tbb, tbh) and no other computed write "
            f"of pc ({len(jumps)} found; C2 F0)", not jumps,
            "; ".join(jumps) + " — the code it reaches has no predecessor in step 8's walk, so its stores and values are not read")
    # C2 F0b, A7: an instruction with no predecessor, other than a function's entry and nop padding, is what a jump the
    # walk has no edge for leaves behind, whatever its form (a bx through a register into its own function: limit 1's
    # list names the forms it knows)
    orphans = [f"{f} 0x{base + fl.insns[j][0]:08x} {fl.insns[j][1]} {fl.insns[j][2]}" for f, fl in flows.items()
               for j in range(1, len(fl.insns)) if not fl.pred[j] and fl.core[j] != "nop"]
    r.check(f"every instruction but a function's entry and nop padding has a predecessor in step 8's walk "
            f"({len(orphans)} without one; C2 F0b)", not orphans,
            "; ".join(orphans) + " — reached by a jump the walk has no edge for: its stores and values are not read")
    # C2 F0, limit 2's class: a store step 8 does not decode is not skipped: store-release (stl*), vector stores (vst*),
    # the unprivileged and coprocessor forms FAIL until they are read, through sp too (C2 F0b, A8: the slot walk does not
    # decode them either). The build targets thumbv7em with no FPU: none today. A push or vpush moves sp (read as such)
    odd = [f"{f} 0x{base + a:08x} {mn} {ops}" for f, fl in flows.items() for j, (a, mn, ops) in enumerate(fl.insns)
           if re.match(r"v?st", fl.core[j]) and store_at(fl, j) is None]
    r.check(f"every store in the object is of a form step 8 reads (str*, strd, strex*, stm*; {len(odd)} other: stl*, "
            f"vst*, strt and the like; C2 F0, F0b)", not odd, "; ".join(odd) + " — a store step 8 does not place")
    busy_source_check(r)
    if busy is None:
        r.check(f"the stores to the busy word ({BUSY_FIELD}) listed", False, "its offset was not found (the probe compile)")
        return
    # C1-R5 A-S2: step 8 reads a field only where the compiler reaches it with an immediate (an add, or the access's
    # own offset); a register offset is read as an element of an array. That holds while the offset fits 12 bits.
    r.check(f"the busy word's offset 0x{busy[0]:x} fits a 12-bit immediate (addw), so the compiler reaches it with an "
            f"immediate, never an index register", busy[0] < 0x1000, "the word moved past 4 KiB into the context: step 8's "
            "reading of a register offset as an array element no longer covers it")
    # every other store to the word in the build: a claim's and a let-down's compare-exchange (exclusive stores,
    # inlined at each claim site) and the masked section's own; a plain store anywhere else writes the word without
    # holding it (§5.11 row 3: a claim is ONE compare-exchange from IDLE). C1-R5 A-S2: a store of the word's width at
    # offset 0 through a register the walk cannot read FAILS (it may be the word), and every exclusive store to the
    # word has a compare-exchange's shape — an ldrex of the word, its value tested against IDLE (the store writes
    # ACTIVE: a claim) or ACTIVE (the store writes IDLE: a let-down), the store on the equal side.
    hdr = (PATCHES / "cfw_context.h").read_text()
    lv = {k: re.search(rf"^#define\s+DMG_BUSY_{k}\s+(\d+)u", hdr, re.M) for k in ("IDLE", "ACTIVE")}
    if not all(lv.values()):
        r.check("DMG_BUSY_IDLE and DMG_BUSY_ACTIVE read from cfw_context.h", False, "a define not found"); return
    idle, active = (int(lv[k].group(1)) for k in ("IDLE", "ACTIVE"))
    want = {idle: active, active: idle}
    print(f"    stores to {BUSY_FIELD} (offset 0x{busy[0]:x}) in the build:")
    outside_plain, unresolved, shapes, n, nx, passed, ncalls, dead, unread, keys, ukeys = [], [], [], 0, 0, [], 0, [], [], [], []
    for f, insns in dis.items():
        fl = flows[f]
        for i, (a, mn, ops) in enumerate(insns):
            # C1-R6 A6-1: a call (or tail call) made while an argument register holds the word's address hands the word
            # to code whose stores step 8 reads as through a base pointer (offset 0), not as the word (plant s2h). An
            # argument register is one the callee may read before writing it (arg_live): a compare-exchange inlined
            # before a call leaves the word's address in a register the callee never reads
            ck = call_kind(insns, i, f) or (("reg", "svc") if fl.core[i] == "svc" else None)   # C2 F0b, A8: an svc
            if ck is not None:
                ncalls += 1
                held = [q for q in ("r0", "r1", "r2", "r3")
                        if any(v[0] == "off" and busy[0] <= v[1] < busy[0] + busy[1] for v in fl.values(i, q))]
                live = [q for q in held if ck[0] != "direct" or arg_live(flows, ck[1], q)]
                if live: passed.append(f"{f} 0x{base + a:08x} {mn} {ops}: {', '.join(live)} = the word's address")
                # C2 F2 (C2-decisions H.2): each such argument by its function, its call's target and its register
                if live:
                    k = call_constant(fl, i, ck[1]) if ck[0] == "reg" and ck[1] != "svc" else None
                    tgt = ck[1] if ck[0] == "direct" else "svc" if ck[1] == "svc" else f"0x{k:08x}" if k is not None else ck[1]
                    keys += [f"{f} {re.sub(r'[.](w|n)$', '', mn)} {tgt} [{q}]" for q in live]
                elif held: dead.append(f"{f} 0x{base + a:08x} -> {ck[1]}: {', '.join(held)}")
                # C2 F0b (the read's answer 3): an argument the stack reading leaves unread passes the check above
                # (the source rule is the backstop); counted, listed, and held to the number read by hand
                uq = [q for q in ("r0", "r1", "r2", "r3")
                      if any(v[0] == "unknown" and v[2:] == ("stack",) for v in fl.values(i, q))
                      and (ck[0] != "direct" or arg_live(flows, ck[1], q))]
                unread += [f"{f} 0x{base + a:08x} {mn} {ops} [{q}]" for q in uq]
                # C2 F2's last fix round (C2-decisions R.2): each by its function, its call's target and its register, as
                # WORD_ARGS_READ holds its sites, so that one site swapped for another at the same count FAILS
                if uq:
                    k = call_constant(fl, i, ck[1]) if ck[0] == "reg" and ck[1] != "svc" else None
                    tgt = ck[1] if ck[0] == "direct" else "svc" if ck[1] == "svc" else f"0x{k:08x}" if k is not None else ck[1]
                    ukeys += [f"{f} {re.sub(r'[.](w|n)$', '', mn)} {tgt} [{q}]" for q in uq]
            if store_at(fl, i) is None: continue
            x = word_access(fl, i, *busy)
            if not x: continue
            where = f"{f} 0x{base + a:08x} {mn} {ops}"
            if x[2] == "unresolved":
                print(f"      {base + a:08x}  {mn:10s} {ops:24s} {f}  (NOT RESOLVED: "
                      + "; ".join(sorted(f"{v[0]}: {v[1]}" for v in fl.values(i, x[3]) if v[0] != "off"))[:160] + ")")
                unresolved.append(where); continue
            inside = any(i0 < i < i1 for i0, i1 in sections.get(f, ()))
            n += 1
            print(f"      {base + a:08x}  {mn:10s} {ops:24s} {f}  ({'exclusive' if x[1] else 'plain'}, "
                  f"{'inside' if inside else 'outside'} the masked section)")
            if not x[1] and not inside: outside_plain.append(where)
            if x[1]:
                nx += 1
                shapes += [f"{where}: {p}" for p in exclusive_shape(fl, i, *busy, want, base)]
    r.check(f"every store to the busy word outside the masked section is an exclusive store, a claim's or a let-down's "
            f"compare-exchange ({n} stores listed above, {len(outside_plain)} plain outside)", n > 0 and not outside_plain,
            "; ".join(outside_plain) or "no store to the word found at all")
    # C3 F5: a store the reading cannot place passes only when it is in STORES_READ, read by hand (function, mnemonic,
    # operands); the check FAILS on any other and when the record names one the build lacks
    sk = sorted(re.sub(r"^(\S+) 0x[0-9a-f]+ ", r"\1 ", u) for u in unresolved)
    sr = b.get("stores_read") or (0, "-", ())
    held_s = sorted(sr[2])
    r.check(f"every store of the word's width ({busy[1]} B) at offset 0, and every store over the word's own offset "
            f"(0x{busy[0]:x}; C2 F0), is placed: the register it goes through is read on every path, or the store was read by "
            f"hand ({len(unresolved)} not resolved, {sr[0]} read by hand at pin {sr[1][:8]}…: STORES_READ)",
            sk == held_s and sr[0] == len(held_s),
            ("not in the record: " + "; ".join(sorted(set(sk) - set(held_s))) + " — may be the word: resolve it, or read it "
             "by hand" if set(sk) - set(held_s) else "") +
            ("; the record names what the build does not have: " + "; ".join(sorted(set(held_s) - set(sk))) if set(held_s) - set(sk) else ""))
    r.check(f"every exclusive store to the busy word ({nx}) is a compare-exchange's: an ldrex of the word, its value "
            f"tested against IDLE ({idle}, the store writes ACTIVE) or ACTIVE ({active}, the store writes IDLE), the "
            f"store on the equal side", nx > 0 and not shapes, "; ".join(shapes) or "no exclusive store to the word")
    if dead: r.note(f"the word's address left in a register the callee does not read ({len(dead)}): " + "; ".join(dead))
    # C2 F2 (C2-decisions H.2): a call whose callee was read at instruction level and never stores through the register
    # is held, by its function, target and register, in WORD_ARGS_READ beside the pin (the reading in DAMAGE.md); the
    # check FAILS on any other such call and when the build's set differs from the record's
    wr = b.get("word_args")
    held_by_hand = sorted(k for k in keys if wr is not None and k in wr[2])
    if held_by_hand: r.note(f"the word's address in an argument register at a call whose callee was read at instruction level "
                            f"and never stores through it (WORD_ARGS_READ, DAMAGE.md): " + "; ".join(held_by_hand))
    want = sorted(wr[2]) if wr is not None else []
    r.check(f"no call is made with the busy word's address in an argument register ({ncalls} calls and tail calls read, "
            f"r0-r3 on every path; C1-R6 A6-1), other than the {len(want)} read at instruction level at pin "
            f"{wr[1][:8] if wr else '-'}… (WORD_ARGS_READ; C2-decisions H.2)", sorted(keys) == want and (wr is None or wr[0] == len(want)),
            ("not in the record: " + "; ".join(sorted(set(keys) - set(want))) + " (" + "; ".join(passed) + ") — the callee "
             "may write the word as through a base pointer, which step 8 does not place: read it at instruction level, or "
             "change the source" if set(keys) - set(want) else "") +
            ("; the record names what the build does not have: " + "; ".join(sorted(set(want) - set(keys))) if set(want) - set(keys) else "") +
            ("" if len(keys) == len(set(keys)) else "; a site appears more than once: " + "; ".join(keys)))
    b["unread_found"] = sorted(ukeys)                     # the sites as UNREAD_ARGS holds them (for reading them by hand)
    rec = b.get("unread_args")
    if rec is not None and sorted(ukeys) != sorted(rec[2]):   # C3 F5: the build's list in the record's form, to read by hand
        r.note("the unread call arguments as UNREAD_ARGS would hold them (read each by hand before it moves): "
               + repr(tuple(sorted(ukeys))))
    if rec is None: r.note(f"{len(unread)} call argument(s) the stack reading leaves unread: " + "; ".join(unread))
    else:
        held = sorted(rec[2])
        r.check(f"the call arguments the stack reading leaves unread, which the check above passes, are the {rec[0]} read "
                f"by hand at pin {rec[1][:8]}…, site for site ({len(unread)}: " + "; ".join(unread) + "; C2 F0b, F2's last fix "
                f"round)", sorted(ukeys) == held and rec[0] == len(held),
                "a new one is read by hand (could it hold the word's address?) before UNREAD_ARGS moves"
                + ("; not in the record: " + "; ".join(sorted(set(ukeys) - set(held))) if set(ukeys) - set(held) else "")
                + ("; in the record, not in the build: " + "; ".join(sorted(set(held) - set(ukeys))) if set(held) - set(ukeys) else "")
                + ("" if set(ukeys) - set(held) or set(held) - set(ukeys) else
                   f"; the same sites, other counts (build {len(ukeys)}, record {len(held)} listing {rec[0]})"))

# C1-R5 A-S2 (a): the busy word in the sources. Every mention of it under patches/ (comments aside) lies in the claim
# or the let-down, as the word of an __atomic_compare_exchange_n, or in damage_engine_decide (the masked section), or
# is its one declaration in the context's struct — whatever registers the compiler picks. C1-R6 A6-1: in
# damage_engine_decide its address is never taken (a helper handed `&ctx->eng_busy` wrote it outside the section and
# passed step 8: focused read A, plant s2h).
BUSY_CX =("damage_engine_claim", "damage_engine_letdown")
BUSY_DECIDE = "damage_engine_decide"

def busy_address_taken(text, s):
    """C1-R6 A6-1: whether the mention of the word at offset s of (comment-blanked) text is used for its address: an
    `&` before the member access that names it (`&ctx->eng_busy`, `&(ctx->eng_busy)`, `&((T *)p)->eng_busy`), or a
    mention not reached through `->` or `.` at all (offsetof and the like: an address made by hand). A binary `&` before
    it reads as taken too: the rule fails closed."""
    def back(j):
        while j > 0 and text[j - 1].isspace(): j -= 1
        return j
    j = back(s)
    if text[j - 2:j] == "->": j -= 2
    elif text[j - 1:j] == ".": j -= 1
    else: return True
    while True:                                   # the postfix expression the member access is made on
        j = back(j)
        if j > 0 and (text[j - 1].isalnum() or text[j - 1] == "_"):
            while j > 0 and (text[j - 1].isalnum() or text[j - 1] == "_"): j -= 1
        elif j > 0 and text[j - 1] in ")]":
            close, depth = text[j - 1], 0
            while j > 0:
                j -= 1
                depth += (text[j] == close) - (text[j] == {")": "(", "]": "["}[close])
                if depth == 0: break
        elif text[j - 2:j] == "->": j -= 2
        elif text[j - 1:j] == ".": j -= 1
        else: break
    while j > 0 and text[j - 1] == "(": j = back(j - 1)
    return j > 0 and text[j - 1] == "&" and text[j - 2:j] != "&&"

def c_blank_comments(text):
    """The text with every comment's characters (newlines kept) made spaces, so offsets and lines stay."""
    return re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)

def busy_source_check(r):
    seen, bad = [], []
    for path in sorted(PATCHES.glob("*.[ch]")):
        text = c_blank_comments(path.read_text())
        # a preprocessor line (continuations included) is no function's: a mention there FAILS; then it is blanked,
        # so a macro's parentheses do not name the block after it
        for m in re.finditer(r"^[ \t]*#(?:[^\n]*\\\n)*[^\n]*", text, re.M):
            for k in re.finditer(r"\b" + BUSY_FIELD + r"\b", m.group(0)):
                line = text.count("\n", 0, m.start() + k.start()) + 1
                seen.append(f"{path.name}:{line} a preprocessor line"); bad.append(f"{path.name}:{line} in a preprocessor line")
        text = re.sub(r"^[ \t]*#(?:[^\n]*\\\n)*[^\n]*", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.M)
        depth, top, owner = 0, 0, None
        for m in re.finditer(r"[{};]|\b" + BUSY_FIELD + r"\b", text):
            tok = m.group(0)
            if tok == "{":
                if depth == 0:
                    head = text[top:m.start()]
                    fn = re.findall(r"([A-Za-z_]\w*)\s*\(", head)
                    owner = fn[-1] if "(" in head and fn else ("struct" if re.search(r"\bstruct\b", head) else "-")
                depth += 1
            elif tok == "}":
                depth -= 1
                if depth == 0: top, owner = m.end(), None
            elif tok == ";":
                if depth == 0: top = m.end()
            else:
                line = text.count("\n", 0, m.start()) + 1
                at = f"{path.name}:{line}"
                where = owner if depth > 0 else "file scope"
                seen.append(f"{at} {where}")
                stmt = text[text.rfind("\n", 0, m.start()) + 1:text.find("\n", m.end())]
                if where in BUSY_CX:
                    if not re.search(r"__atomic_compare_exchange_n\s*\(\s*&\s*\w+\s*->\s*$", text[max(0, m.start() - 120):m.start()]):
                        bad.append(f"{at} in {where}: not the word of an __atomic_compare_exchange_n")
                elif where == BUSY_DECIDE:
                    # C1-R6 A6-1: the decision reads and writes the word itself; its address leaves the function only
                    # as a compare-exchange's word in the claim or the let-down
                    if busy_address_taken(text, m.start()): bad.append(f"{at} in {where}: its address is taken")
                elif where == "struct" and path.name == "cfw_context.h" and re.fullmatch(r"\s*volatile\s+uint8_t\s+" + BUSY_FIELD + r"\s*;\s*", stmt):
                    pass
                else:
                    bad.append(f"{at} in {where}")
    r.check(f"the busy word in the sources: {len(seen)} mention(s), each in {' or '.join(BUSY_CX)} as an "
            f"__atomic_compare_exchange_n's word, in {BUSY_DECIDE} with its address not taken, or its declaration in "
            f"cfw_context.h ("
            + "; ".join(seen) + ")", bool(seen) and not bad, "; ".join(bad) + " — the word is touched only by the claim, "
            "the let-down and the decision (§5.11 row 3)")

# C2 F0: hand-laid objects for step 8 as a whole (masked_check on llvm-objdump's text). STEP8_BASE passes: a claim's
# compare-exchange and a decision's masked section. Each plant is one more function: (name, rows, the start of the
# check it must FAIL, or None for a look-alike that must pass). C1's step 8 passes every one of them (the watch:
# Damage private/c2-design/C2-F0-built.md).
STEP8_BASE = [("damage_engine_claim", [
    (0x0, "addw", "r2, r0, #0xd88"), (0x4, "movs", "r1, #0x1"), (0x6, "ldrexb", "r3, [r2]"), (0xa, "cmp", "r3, #0x0"),
    (0xc, "bne", "0x18 <damage_engine_claim+0x18>"), (0xe, "strexb", "r12, r1, [r2]"), (0x12, "cmp.w", "r12, #0x0"),
    (0x16, "bne", "0x6 <damage_engine_claim+0x6>"), (0x18, "bx", "lr")]), ("damage_engine_decide", [
    (0x1a, "mrs", "r2, basepri"), (0x1e, "mov.w", "r1, #0x30"), (0x22, "msr", "basepri, r1"),
    (0x26, "ldrb.w", "r1, [r0, #0xd88]"), (0x2a, "cmp", "r1, #0x0"), (0x2c, "movs", "r1, #0x0"),
    (0x2e, "strb.w", "r1, [r0, #0xd88]"), (0x32, "msr", "basepri, r2"), (0x36, "bx", "lr")])]
_EVERY_JUMP, _PLACED, _PLAIN = "every jump in the object", "every store of the word's width", "every store to the busy word outside"
_ORPHAN, _FORM, _CALLWORD = "every instruction but a function's entry", "every store in the object is of a form", "no call is made"
STEP8_PLANTS = [
    # limit 1: a table branch; the case that stores through the word's address has no predecessor in the walk
    ("plant_l1_tbb", [(0x40, "addw", "r3, r0, #0xd88"), (0x44, "tbb", "[pc, r1]"), (0x48, "01", "02 .short 0x0201"),
                (0x4a, "bx", "lr"), (0x4c, "movs", "r2, #0x0"), (0x4e, "strb", "r2, [r3]"), (0x50, "bx", "lr")], _EVERY_JUMP),
    ("plant_l1_chain", [(0x40, "str", "lr, [sp, #-4]!"), (0x44, "cmp", "r1, #0x1"), (0x46, "bne", "0x4e <plant_l1_chain+0xe>"),
                  (0x48, "movs", "r2, #0x0"), (0x4a, "strb", "r2, [r0, #0x5]"), (0x4c, "nop", ""),
                  (0x4e, "ldr", "pc, [sp], #4")], None),
    # limit 2: the word's own offset through a base the walk cannot read (r1 after a call); its class, a store-multiple
    ("plant_l2_unread", [(0x40, "push", "{r7, lr}"), (0x42, "bl", "0x0 <damage_engine_claim>"), (0x46, "movs", "r2, #0x1"),
                   (0x48, "strb.w", "r2, [r1, #0xd88]"), (0x4c, "pop", "{r7, pc}")], _PLACED),
    ("plant_l2_stm", [(0x40, "addw", "r1, r0, #0xd84"), (0x44, "movs", "r2, #0x0"), (0x46, "movs", "r3, #0x0"),
                (0x48, "stm.w", "r1, {r2, r3}"), (0x4c, "bx", "lr")], _PLAIN),
    ("plant_l2_vst", [(0x40, "addw", "r1, r0, #0xd80"), (0x44, "vstrb.8", "q0, [r1]"), (0x48, "bx", "lr")],
     "every store in the object is of a form"),
    ("plant_l2_beside", [(0x40, "push", "{r7, lr}"), (0x42, "bl", "0x0 <damage_engine_claim>"), (0x46, "movs", "r2, #0x1"),
                   (0x48, "str.w", "r2, [r1, #0xd84]"), (0x4c, "addw", "r3, r0, #0xd8c"), (0x50, "stm.w", "r3, {r1, r2}"),
                   (0x54, "pop", "{r7, pc}")], None),
    # limit 3: the word's address spilled through a copy of sp over a slot that held the context, then reloaded
    ("plant_l3_copy", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "str", "r0, [sp, #0x8]"),
                 (0x46, "addw", "r1, r0, #0xd88"), (0x4a, "add", "r3, sp, #0x8"), (0x4c, "str", "r1, [r3]"),
                 (0x4e, "ldr", "r2, [sp, #0x8]"), (0x50, "movs", "r1, #0x1"), (0x52, "strb", "r1, [r2]"),
                 (0x54, "add", "sp, #0x10"), (0x56, "pop", "{r4, pc}")], _PLAIN),
    ("plant_l3_other_slot", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "str", "r0, [sp, #0x8]"),
                       (0x46, "addw", "r1, r0, #0xd88"), (0x4a, "add", "r3, sp, #0xc"), (0x4c, "str", "r1, [r3]"),
                       (0x4e, "ldr", "r2, [sp, #0x8]"), (0x50, "movs", "r1, #0x1"), (0x52, "strb", "r1, [r2]"),
                       (0x54, "add", "sp, #0x10"), (0x56, "pop", "{r4, pc}")], None),
    # limit 4: a long multiply's RdHi used as a base; its class, an ldm or stm's writeback
    ("plant_l4_umull", [(0x40, "add.w", "r3, r0, #0x10"), (0x44, "umull", "r1, r3, r1, r2"), (0x48, "movs", "r2, #0x1"),
                  (0x4a, "strb", "r2, [r3]"), (0x4c, "bx", "lr")], _PLACED),
    ("plant_l4_stm_wb", [(0x40, "addw", "r1, r0, #0xd80"), (0x44, "movs", "r2, #0x0"), (0x46, "movs", "r3, #0x0"),
                   (0x48, "stm", "r1!, {r2, r3}"), (0x4a, "movs", "r2, #0x1"), (0x4c, "strb", "r2, [r1]"),
                   (0x4e, "bx", "lr")], _PLAIN),
    ("plant_l4_quotient", [(0x40, "umull", "r1, r3, r1, r2"), (0x44, "lsrs", "r3, r3, #0x6"), (0x46, "strb", "r3, [r0, #0x5]"),
                     (0x48, "bx", "lr")], None),
    # C2 F0b (the focused read before F1, subject A; each FAILS C2 F0's step 8 nowhere, the watch: Damage
    # private/c2-design/C2-F0b-built.md). A1: r3 is sp + 8 on one path only, so `str r0, [r3]` is no certain write of
    # slot 8 (it held the word's address), and a load through r3 may read the argument r2, not slot 8
    ("plant_a1_join_store", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "addw", "r1, r0, #0xd88"),
        (0x48, "str", "r1, [sp, #0x8]"), (0x4a, "mov", "r3, r2"), (0x4c, "cmp", "r2, #0x0"), (0x4e, "it", "eq"),
        (0x50, "addeq", "r3, sp, #0x8"), (0x52, "str", "r0, [r3]"), (0x54, "ldr", "r2, [sp, #0x8]"),
        (0x56, "movs", "r1, #0x1"), (0x58, "strb", "r1, [r2]"), (0x5a, "add", "sp, #0x10"), (0x5c, "pop", "{r4, pc}")], _PLACED),
    ("plant_a1_join_load", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "movs", "r1, #0x0"),
        (0x46, "str", "r1, [sp, #0x8]"), (0x48, "mov", "r3, r2"), (0x4a, "cbnz", "r2, 0x4e <plant_a1_join_load+0xe>"),
        (0x4c, "add", "r3, sp, #0x8"), (0x4e, "ldr", "r2, [r3]"), (0x50, "movs", "r1, #0x1"),
        (0x52, "strb.w", "r1, [r2, #0xd88]"), (0x56, "add", "sp, #0x10"), (0x58, "pop", "{r4, pc}")], _PLACED),
    ("plant_a1_join_both", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "addw", "r1, r0, #0xd88"),
        (0x48, "str", "r1, [sp, #0x8]"), (0x4a, "add", "r3, sp, #0x8"), (0x4c, "cmp", "r2, #0x0"), (0x4e, "it", "eq"),
        (0x50, "addeq", "r3, sp, #0x8"), (0x52, "str", "r0, [r3]"), (0x54, "ldr", "r2, [sp, #0x8]"),
        (0x56, "movs", "r1, #0x1"), (0x58, "strb", "r1, [r2]"), (0x5a, "add", "sp, #0x10"), (0x5c, "pop", "{r4, pc}")], None),
    # A2: two paths meet at the store with different offsets, one the word's (laid out the other way round, C1 found it)
    ("plant_a2_join_delta", [(0x40, "cbz", "r1, 0x48 <plant_a2_join_delta+0x8>"), (0x42, "addw", "r0, r0, #0xd88"),
        (0x46, "b", "0x4a <plant_a2_join_delta+0xa>"), (0x48, "adds", "r0, #0x4"), (0x4a, "movs", "r2, #0x1"),
        (0x4c, "strb", "r2, [r0]"), (0x4e, "bx", "lr")], _PLAIN),
    ("plant_a2_join_beside", [(0x40, "cbz", "r1, 0x48 <plant_a2_join_beside+0x8>"), (0x42, "addw", "r0, r0, #0xd80"),
        (0x46, "b", "0x4a <plant_a2_join_beside+0xa>"), (0x48, "adds", "r0, #0x4"), (0x4a, "movs", "r2, #0x1"),
        (0x4c, "strb", "r2, [r0]"), (0x4e, "bx", "lr")], None),
    # A4: a copy of sp taken before sp moves names the old sp: r3 is the new sp + 8, so `str r1, [r3]` writes slot 8
    ("plant_a4_stale", [(0x40, "push", "{r4, lr}"), (0x42, "add", "r3, sp, #0x0"), (0x44, "sub", "sp, #0x8"),
        (0x46, "str", "r0, [sp, #0x8]"), (0x48, "addw", "r1, r0, #0xd88"), (0x4c, "str", "r1, [r3]"),
        (0x4e, "ldr", "r2, [sp, #0x8]"), (0x50, "movs", "r1, #0x1"), (0x52, "strb", "r1, [r2]"),
        (0x54, "add", "sp, #0x8"), (0x56, "pop", "{r4, pc}")], _PLAIN),
    ("plant_a4_after", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x8"), (0x44, "add", "r3, sp, #0x0"),
        (0x46, "str", "r0, [sp, #0x8]"), (0x48, "addw", "r1, r0, #0xd88"), (0x4c, "str", "r1, [r3]"),
        (0x4e, "ldr", "r2, [sp, #0x8]"), (0x50, "movs", "r1, #0x1"), (0x52, "strb", "r1, [r2]"),
        (0x54, "add", "sp, #0x8"), (0x56, "pop", "{r4, pc}")], None),
    # A5: a fill walked down from one past a local array's end reaches slot 0x14 below the lowest offset in the text
    ("plant_a5_below", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x20"), (0x44, "str", "r0, [sp, #0x14]"),
        (0x46, "addw", "r1, r0, #0xd88"), (0x4a, "add", "r3, sp, #0x20"), (0x4c, "str", "r1, [r3, #-4]!"),
        (0x50, "subs", "r2, #0x1"), (0x52, "bne", "0x4c <plant_a5_below+0xc>"), (0x54, "ldr", "r2, [sp, #0x14]"),
        (0x56, "movs", "r1, #0x1"), (0x58, "strb", "r1, [r2]"), (0x5a, "add", "sp, #0x20"), (0x5c, "pop", "{r4, pc}")], _PLACED),
    ("plant_a5_above", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x20"), (0x44, "str", "r0, [sp, #0x14]"),
        (0x46, "addw", "r1, r0, #0xd88"), (0x4a, "add", "r3, sp, #0x18"), (0x4c, "str", "r1, [r3], #4"),
        (0x50, "subs", "r2, #0x1"), (0x52, "bne", "0x4c <plant_a5_above+0xc>"), (0x54, "ldr", "r2, [sp, #0x14]"),
        (0x56, "movs", "r1, #0x1"), (0x58, "strb", "r1, [r2]"), (0x5a, "add", "sp, #0x20"), (0x5c, "pop", "{r4, pc}")], None),
    # A7: a jump through a register into its own function leaves the store it reaches with no predecessor
    ("plant_a7_orphan", [(0x40, "addw", "r4, r0, #0xd88"), (0x44, "bx", "r2"), (0x46, "movs", "r1, #0x1"),
        (0x48, "strb", "r1, [r4]"), (0x4a, "bx", "lr")], _ORPHAN),
    ("plant_a7_tail", [(0x40, "movs", "r1, #0x1"), (0x42, "bx", "r12"), (0x44, "nop", ""), (0x46, "nop", "")], None),
    # A8: a vector store over a slot through sp; an svc handed a slot's address writes the slot, as a call does; an svc
    # handed the word's address, as a call is
    ("plant_a8_vstr", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "str", "r0, [sp, #0x8]"),
        (0x46, "vstr", "d0, [sp, #0x8]"), (0x4a, "ldr", "r2, [sp, #0x8]"), (0x4c, "movs", "r1, #0x1"),
        (0x4e, "strb", "r1, [r2]"), (0x50, "add", "sp, #0x10"), (0x52, "pop", "{r4, pc}")], _FORM),
    ("plant_a8_strd", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "str", "r0, [sp, #0x8]"),
        (0x46, "strd", "r2, r3, [sp, #0x8]"), (0x4a, "ldr", "r2, [sp, #0x8]"), (0x4c, "movs", "r1, #0x1"),
        (0x4e, "strb", "r1, [r2]"), (0x50, "add", "sp, #0x10"), (0x52, "pop", "{r4, pc}")], None),
    ("plant_a8_svc", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "str", "r0, [sp, #0x8]"),
        (0x46, "add", "r0, sp, #0x8"), (0x48, "svc", "#0x0"), (0x4a, "ldr", "r2, [sp, #0x8]"), (0x4c, "movs", "r1, #0x1"),
        (0x4e, "strb", "r1, [r2]"), (0x50, "add", "sp, #0x10"), (0x52, "pop", "{r4, pc}")], _PLACED),
    ("plant_a8_svc_above", [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x10"), (0x44, "str", "r0, [sp, #0x8]"),
        (0x46, "add", "r0, sp, #0xc"), (0x48, "svc", "#0x0"), (0x4a, "ldr", "r2, [sp, #0x8]"), (0x4c, "movs", "r1, #0x1"),
        (0x4e, "strb", "r1, [r2]"), (0x50, "add", "sp, #0x10"), (0x52, "pop", "{r4, pc}")], None),
    ("plant_a8_svc_word", [(0x40, "addw", "r0, r0, #0xd88"), (0x44, "svc", "#0x0"), (0x46, "bx", "lr")], _CALLWORD),
    ("plant_a8_svc_beside", [(0x40, "addw", "r0, r0, #0xd84"), (0x44, "svc", "#0x0"), (0x46, "bx", "lr")], None),
    # limit 2's base kinds: a store over the word's offset through a base read as an index
    ("plant_l2_index", [(0x40, "add", "r1, r0, r2"), (0x42, "movs", "r3, #0x1"), (0x44, "strb.w", "r3, [r1, #0xd88]"),
        (0x48, "bx", "lr")], _PLACED),
    ("plant_l2_index_beside", [(0x40, "add", "r1, r0, r2"), (0x42, "movs", "r3, #0x1"), (0x44, "str.w", "r3, [r1, #0xd84]"),
        (0x48, "bx", "lr")], None)]

def step8_text(fns):
    """llvm-objdump -dr's text for [(function, rows)] (C2 F0's hand-laid objects)."""
    return "\n".join(f"{rows[0][0]:08x} <{name}>:\n" + "".join(f"{a:8x}: \t{mn}\t{ops}\n" for a, mn, ops in rows)
                     for name, rows in fns)

def step8_fails(module, plant_rows=None, name="plant", record=None, word=None):
    """The checks `module`'s step 8 FAILS on STEP8_BASE plus one plant (its printing kept out of the way); `record`, the
    unread call arguments' number as UNREAD_ARGS gives it (C2 F0b); `word`, the A6-1 sites read by hand as WORD_ARGS_READ
    gives them (C2 F2)."""
    import io, contextlib
    r = module.Report()
    with contextlib.redirect_stdout(io.StringIO()):
        module.masked_check({"dis": step8_text(STEP8_BASE + ([(name, plant_rows)] if plant_rows else [])), "base": 0,
                             "busy": (0xd88, 1), "unread_args": record, "word_args": word}, r)
    return r.fails

def selftest():
    """The kept tests of steps 7 and 8's readers on synthetic code (C1-R6: note 5a's probe from focused read A, and one
    case each for A6-1's source rule, A6-2 (a) and (b) and note 5e; C2 F0: step 8 whole on each plant of STEP8_PLANTS,
    and the stack's other routes; C2 F0b: the plants for the focused read's corrections, and the unread-argument
    record; the C2 flash review's A4: steps 5 and 6's new checks on the stock image, header_selftest).
    `python3 tools/verify.py --selftest`."""
    def F(rows): return Flow("syn", [(a, mn, ops) for a, mn, ops in rows])
    ok = []
    def t(name, got, want): ok.append(got == want); print(f"  {'PASS' if got == want else 'FAIL'}  {name}" + ("" if got == want else f": got {got!r}, want {want!r}"))
    # note 5a: a conditional return before a byte store through the register the pop would restore
    fl = F([(0x0, "push", "{r4, lr}"), (0x2, "mov", "r4, r0"), (0x4, "cmp", "r1, #0x0"), (0x6, "it", "eq"),
            (0x8, "popeq", "{r4, pc}"), (0xa, "strb", "r1, [r4]"), (0xc, "pop", "{r4, pc}")])
    t("5a: a conditional pop of pc writes nothing on the path that goes on", fl.values(5, "r4"), {("off", 0)})
    t("5a: so the store is placed (a base pointer at offset 0), not unresolved", word_access(fl, 5, 0xd88, 1), None)
    # A6-2 (a): a call register a load gives on one path and a movw/movt pair on the other (plant n7g's shape)
    rows = [(0x0, "push", "{r4, lr}"), (0x2, "cmp", "r0, #0x0"), (0x4, "beq", "0xe <syn+0xe>"), (0x6, "ldr", "r1, [r0, #0x10]"),
            (0x8, "b", "0x16 <syn+0x16>"), (0xa, "nop", ""), (0xe, "movw", "r1, #0xa565"), (0x12, "movt", "r1, #0x4c"),
            (0x16, "blx", "r1"), (0x18, "pop", "{r4, pc}")]
    t("A6-2 a: one path loads the callee: not resolved", call_constant(F(rows), 8, "r1"), None)
    rows[3] = (0x6, "movw", "r1, #0xa565"); rows[4:5] = [(0x8, "movt", "r1, #0x4c"), (0xc, "b", "0x16 <syn+0x16>")]
    t("A6-2 a: both paths give the one constant: resolved", call_constant(F(rows), 9, "r1"), 0x004CA565)
    # A6-2 (b): a call to a global function is read from its relocation; a relocated movw is no constant
    d = parse_dis("00000000 <f>:\n       0:      \tbl\t0x0 <f> @ imm = #-0x4\n\t\t\t00000000:  R_ARM_THM_CALL\tg\n"
                  "       4:      \tmovw\tr0, #0xfff0\n\t\t\t00000004:  R_ARM_THM_MOVW_PREL_NC\ttbl\n       8:      \tbx\tlr\n\n"
                  "0000000c <g>:\n       c:      \tbx\tlr\n")
    t("A6-2 b: the relocated bl calls g", call_kind(d["f"], 0, "f"), ("direct", "g"))
    t("A6-2 b: the relocated movw is not a constant", {v[0] for v in Flow("f", d["f"]).values(2, "r0")}, {"other"})
    # note 5e: the record's entry binds to the call loaded from the record's address plus its offset, and to no other
    rows = [(0x0, "movw", "r0, #0xb024"), (0x4, "movt", "r0, #0x70"), (0x8, "ldr", "r7, [r0, #0x2c]"), (0xa, "blx", "r7")]
    t("5e: the call loaded through the record's entry binds", record_load(F(rows), 3, "r7", 0x0070B024, 0x2C), True)
    rows[2] = (0x8, "ldr", "r7, [r0, #0x28]")
    t("5e: a call loaded through another offset does not", record_load(F(rows), 3, "r7", 0x0070B024, 0x2C), False)
    rows[2:4] = [(0x8, "ldr", "r1, [r1]"), (0xa, "ldr", "r7, [r1, #0x2c]"), (0xc, "blx", "r7")]
    t("5e: nor one loaded from another record", record_load(F(rows), 4, "r7", 0x0070B024, 0x2C), False)
    # A6-1: the call check's arguments are the registers the callee reads before writing them
    flg = {"g": Flow("g", [(0x0, "ldrb", "r1, [r0]"), (0x2, "adds", "r2, r1, #0x1"), (0x4, "bx", "lr")])}
    t("A6-1: the callee's arguments are what it reads before writing", [q for q in ("r0", "r1", "r2", "r3")
                                                                        if arg_live(flg, "g", q)], ["r0"])
    # A6-1: the source rule's reading of an address taken
    for s, want in (("p = &ctx->eng_busy;", True), ("x(&(ctx->eng_busy));", True), ("q = &((T *)p)->eng_busy;", True),
                    ("n = offsetof(T, eng_busy);", True), ("ctx->eng_busy = 1u;", False), ("if (ctx->eng_busy == 0u)", False),
                    ("a[i].eng_busy = 0;", False), ("v = c && ctx->eng_busy;", False)):
        t(f"A6-1: {s!r} takes the address: {want}", busy_address_taken(s, s.index("eng_busy")), want)
    # C2 F0: step 8 whole on each plant: the base passes; a plant FAILS its check; a look-alike passes
    me = sys.modules[__name__]
    t("C2 F0: step 8 passes the hand-laid base", step8_fails(me), [])
    for name, rows, want in STEP8_PLANTS:
        got = step8_fails(me, rows, name)
        t(f"C2 F0{'b' if name.startswith(('plant_a', 'plant_l2_index')) else ''}: {name}: step 8 " +
          (f"FAILS `{want}…`" if want else "passes"), any(f.startswith(want) for f in got) if want else got, True if want else [])
    # C2 F0b (answer 3): an argument the stack reading leaves unread (r0 from a slot read across the frame's sp move,
    # which damage_engine_claim reads) is held to the number recorded
    rows = [(0x40, "push", "{r4, lr}"), (0x42, "sub", "sp, #0x8"), (0x44, "ldr", "r0, [sp, #0x4]"),
            (0x46, "bl", "0x0 <damage_engine_claim>"), (0x4a, "add", "sp, #0x8"), (0x4c, "pop", "{r4, pc}")]
    site = "plant_unread bl damage_engine_claim [r0]"
    t("C2 F0b: plant_unread against an empty record: step 8 FAILS `the call arguments the stack reading…`",
      any(f.startswith("the call arguments the stack reading") for f in step8_fails(me, rows, "plant_unread", (0, "-", ()))), True)
    t("C2 F0b: plant_unread against a record holding its site: step 8 passes",
      step8_fails(me, rows, "plant_unread", (1, "-", (site,))), [])
    # C2 F2's last fix round (C2-decisions R.2): the record is a list, so one site swapped for another at the same count FAILS
    t("C2 F2: plant_unread against a record of 1 naming another site (the count alone would pass): step 8 FAILS",
      any(f.startswith("the call arguments the stack reading")
          for f in step8_fails(me, rows, "plant_unread", (1, "-", ("plant_unread bl damage_engine_claim [r1]",)))), True)
    # C2 F0, limit 3: the stack's other routes, read on the slot's walk (C1 read the context, offset 0, in each)
    pre = [(0x0, "push", "{r4, lr}"), (0x2, "sub", "sp, #0x10"), (0x4, "str", "r0, [sp, #0x8]")]
    fl = F(pre + [(0x6, "add", "r0, sp, #0x8"), (0x8, "bl", "0x40 <g>"), (0xc, "ldr", "r2, [sp, #0x8]"), (0xe, "bx", "lr")])
    t("limit 3: a call that has the slot's address writes it", {v[0] for v in fl.values(6, "r2")}, {"unknown"})
    fl = F(pre + [(0x6, "push", "{r5}"), (0x8, "ldr", "r2, [sp, #0x8]"), (0xa, "bx", "lr")])
    t("limit 3: sp moved, the slot is another word", {v[0] for v in fl.values(5, "r2")}, {"unknown"})
    fl = F(pre + [(0x6, "add", "r3, sp, #0x4"), (0x8, "strb", "r1, [r3, r2]"), (0xa, "ldr", "r2, [sp, #0x8]"), (0xc, "bx", "lr")])
    t("limit 3: a register offset from a copy of sp covers the slots above it", {v[0] for v in fl.values(6, "r2")}, {"unknown"})
    fl = F(pre + [(0x6, "addw", "r1, r0, #0xd88"), (0x8, "str", "r1, [sp, #0x8]"), (0xa, "add", "r3, sp, #0x8"),
                  (0xc, "ldr", "r2, [r3]"), (0xe, "bx", "lr")])
    t("limit 3: a load through a copy of sp reads the slot", fl.values(7, "r2"), {("off", 0xd88)})
    # C2 F0, limit 4's class: the second core register of a vmov, what an svc leaves in r0
    fl = F([(0x0, "mov", "r1, r0"), (0x2, "vmov", "r2, r1, d0"), (0x6, "svc", "#0x0"), (0x8, "bx", "lr")])
    t("limit 4: a vmov to two core registers writes the second", {v[0] for v in fl.values(2, "r1")}, {"unknown"})
    t("limit 4: an svc writes r0", {v[0] for v in fl.values(3, "r0")}, {"unknown"})
    # C2 F2: step 6's named new site — the one new site named passes; its entry removed, a second site, or a name with
    # no such site FAILS (C3 F0: on C2's site as the example, now that NAMED_NEW_SITES is empty)
    t("C2 F2: step 6: the one new site 0x00443FB0, named, passes", new_site_problems([0x00443FB0], C2_INPUT_SITE), ([], []))
    t("C2 F2: step 6: its entry removed FAILS it", new_site_problems([0x00443FB0], {}), ([0x00443FB0], []))
    t("C2 F2: step 6: a second new site FAILS", new_site_problems([0x00443FB0, 0x00450000], C2_INPUT_SITE), ([0x00450000], []))
    t("C2 F2: step 6: a name the build lacks FAILS", new_site_problems([], C2_INPUT_SITE), ([], [0x00443FB0]))
    # C3 F0: against the installed C2 build, C2's site is not new; C3 F2 (C3-decisions I): the destroy site is the one named
    t("C3 F2: step 6: the destroy site 0x00493DAC, named, passes", new_site_problems([0x00493DAC], NAMED_NEW_SITES["c2"]), ([], []))
    t("C3 F0: step 6: C2's site seen as new again (the reference left at c1) FAILS",
      new_site_problems([0x00493DAC, 0x00443FB0], NAMED_NEW_SITES["c2"]), ([0x00443FB0], []))
    t("C3 F2: step 6: a build without the destroy site FAILS (a name the build lacks)", new_site_problems([], NAMED_NEW_SITES["c2"]),
      ([], [0x00493DAC]))
    t("C4 FXa: step 6: the reference left at c2 with c3's (empty) record: C3's destroy site seen as new FAILS",
      new_site_problems([0x00493DAC], NAMED_NEW_SITES["c3"]), ([0x00493DAC], []))
    t("C4 FXa: step 6: a ref with no record (a hash, a typo) holds none: a new site FAILS",
      new_site_problems([0x00493DAC], NAMED_NEW_SITES.get("58741c4", {})), ([0x00493DAC], []))
    # C4 FXa: step 4's second reader on each plant of THUMB_PLANTS: (FAILS, the (target, form) pairs it read)
    for name, text, words, want in THUMB_PLANTS:
        hits, bad = thumb_audit(thumb_targets(parse_dis(text), words.get, 0x00794324), 0x00438000, 0x00794324)
        t(f"C4 FXa: step 4: {name}: " + ("FAILS" if want[0] else "passes"), (bool(bad), sorted({(x[4], x[5]) for x in hits})), want)
    # C2 F2: the input hook's exits, on the hook as clang lays it out (the candidate's object, 2026-11-18) and on plants
    for name, rows, want in HOOK_PLANTS:
        got = input_hook_exits({INPUT_HOOK: rows})
        t(f"C2 F2: the hook's exits: {name}: " + (f"FAILS `{want}…`" if want else "passes"),
          any(want in p for p in got[0]) if want else got, True if want else ([], 1))
    # C2 F2 (C2-decisions H.2): the A6-1 sites read by hand are held as a set beside the pin — the word's address in r3 at
    # a call through a register to the stock flush passes only with the record naming it, and FAILS when it names another
    rows = [(0x40, "addw", "r3, r0, #0xd88"), (0x44, "movw", "r1, #0x510f"), (0x48, "movt", "r1, #0x47"), (0x4c, "blx", "r1"),
            (0x4e, "bx", "lr")]
    key = "plant_word blx 0x0047510f [r3]"
    t("C2 F2: an A6-1 site with no record: step 8 FAILS `no call is made…`",
      any(f.startswith(_CALLWORD) for f in step8_fails(me, rows, "plant_word")), True)
    t("C2 F2: the same site held in the record: step 8 passes", step8_fails(me, rows, "plant_word", word=(1, "-", (key,))), [])
    t("C2 F2: a record naming another site: step 8 FAILS `no call is made…` (the set differs)",
      any(f.startswith(_CALLWORD) for f in step8_fails(me, rows, "plant_word", word=(1, "-", ("plant_word blx 0x0047510f [r2]",)))), True)
    t("C2 F2: a record naming a site the build lacks: step 8 FAILS `no call is made…`",
      any(f.startswith(_CALLWORD) for f in step8_fails(me, None, word=(1, "-", (key,)))), True)
    # C2 F2: step 7's 1 KiB plant (C1's F3 form) on the candidate's figures: Damage's chain under the copy hook, 588 B,
    # within the stock copy's 1,512 B; with 1 KiB more in damage_engine_present's frame it is not
    fr = {HOOK: (40, "static"), ENGINE_FN: (96, "static"), "damage_motion_paint": (272, "static"),
          "damage_motion_source": (128, "static"), "damage_render_scaled": (92, "static")}
    calls = {HOOK: {ENGINE_FN}, ENGINE_FN: {"damage_motion_paint"}, "damage_motion_paint": {"damage_motion_source"},
             "damage_motion_source": {"damage_render_scaled"}}
    t("C2 F2: step 7: the engine's chain, 588 B, is within the stock copy's chain", static_chain(ENGINE_FN, calls, fr)[0] <= STOCK_COPY_CHAIN, True)
    fr[ENGINE_FN] = (96 + 1024, "static")
    t("C2 F2: step 7: a planted 1 KiB array in damage_engine_present takes it past (the check FAILS)",
      static_chain(ENGINE_FN, calls, fr)[0] <= STOCK_COPY_CHAIN, False)
    # C3 X2 (C3-decisions U): step 7 walks the destroy site's root on the ui_task as it walks the input hook — on the
    # candidate's frames it passes; with a 48 KiB array planted under it (in damage_motion_send) the check FAILS, which
    # it cannot if the root is not walked
    class Quiet(Report):
        def check(self, label, ok, detail=""):
            if not ok: self.fails.append(label)
        def note(self, text): pass
    fr = {INPUT_HOOK: (40, "static"), DESTROY_FN: (32, "static"), "damage_motion_send_ui": (24, "static"),
          "damage_motion_send": (96, "static"), "damage_send_package": (40, "static")}
    calls = {DESTROY_FN: {"damage_motion_send_ui"}, "damage_motion_send_ui": {"damage_motion_send"},
             "damage_motion_send": {"damage_send_package"}}
    q = Quiet(); ui_task_check(q, calls, fr, {}, None, {})
    t("C3 X2: step 7: the ui_task roots (the input hook, damage_container_destroy) on the candidate's frames pass", q.fails, [])
    fr["damage_motion_send"] = (96 + 0xC000, "static")
    q = Quiet(); ui_task_check(q, calls, fr, {}, None, {})
    t("C3 X2: step 7: a 48 KiB array planted under damage_container_destroy FAILS its ui_task check (the root is walked)",
      [f.split("'")[0] for f in q.fails], [DESTROY_FN])
    header_selftest(t)
    print(f"selftest: {sum(ok)} of {len(ok)} pass")
    return 0 if all(ok) else 1

def header_selftest(t):
    """C2 flash review A4: step 5's header checks and step 6's classes on the stock image (DEFAULT_STOCK) and the
    committed patch set, each check made to FAIL by one changed byte, one moved patch or a wrong CRC."""
    if not DEFAULT_STOCK.exists():
        t(f"A4: the stock image is at {DEFAULT_STOCK} (./build_cfw.sh --skip-venv fetches it)", False, True)
        return
    stock = DEFAULT_STOCK.read_bytes()
    spec = json.loads(PATCH_JSON.read_text())
    sys.path.insert(0, str(PATCHES))
    out = load_module("apply_patches", PATCHES / "apply_patches.py").apply_ops(stock, spec["patches"])
    t("A4: the committed patch set gives its pinned output", sha(out), spec["output_sha256"])
    keys = (("the header code", "stock"), ("the preamble CRC-32", "pre_crc"), ("every component's", "crc32c"),
            ("every TOC size", "size"), ("the preamble's top byte", "top"), ("the header of", "read"))
    def failed(img, c32c=crc32c):
        return sorted(next(k for p, k in keys if lbl.startswith(p)) for lbl, ok, _ in header_check(stock, img, c32c) if not ok)
    comps = container(out)
    m = mainapp(comps)
    pay = m["off"] + 128
    def mut(*flips, fix=False):
        """`out` with each (offset, xor) applied; fix: the main app's CRC-32Cs then recomputed, as a fixer that forgets
        the preamble CRC-32 writes them — the image g2flash.py's validate_firmware accepts (it checks those, not this)."""
        b = bytearray(out)
        for off, x in flips: b[off] ^= x
        if fix:
            crc = crc32c(bytes(b[pay:pay + m["ps"]]))
            struct.pack_into("<I", b, m["toc"] + 12, crc); struct.pack_into("<I", b, m["off"] + 12, crc)
        return bytes(b)
    # A4 (a): step 5's header checks
    t("A4 (a): step 5's header checks pass the stock image and the output", failed(out), [])
    t("A4 (a): one byte of the preamble changed (payload+8), the CRC-32Cs recomputed: FAILS the preamble CRC-32 alone",
      failed(mut((pay + 8, 0x01), fix=True)), ["pre_crc"])
    t("A4 (a): one byte of the preamble changed (payload+8), nothing recomputed: FAILS the preamble CRC-32 and the "
      "CRC-32Cs", failed(mut((pay + 8, 0x01))), ["crc32c", "pre_crc"])
    t("A4 (a): one bit of the stored preamble CRC-32 (payload+4), the CRC-32Cs recomputed: FAILS the preamble CRC-32",
      failed(mut((pay + 4, 0x80), fix=True)), ["pre_crc"])
    t("A4 (a): one byte of the main app's code (payload+0x1000), the CRC-32Cs recomputed: FAILS the preamble CRC-32",
      failed(mut((pay + 0x1000, 0x01), fix=True)), ["pre_crc"])
    t("A4 (a): one byte of the main app's TOC CRC-32C: FAILS the CRC-32Cs alone", failed(mut((m["toc"] + 12, 0x01))),
      ["crc32c"])
    t("A4 (a): one byte of the main app's subheader CRC-32C: FAILS the CRC-32Cs alone", failed(mut((m["off"] + 12, 0x01))),
      ["crc32c"])
    t("A4 (a): one byte of [0]'s payload (another component): FAILS the CRC-32Cs alone",
      failed(mut((comps[0]["off"] + 128 + 0x100, 0x01))), ["crc32c"])
    t("A4 (a): the main app's TOC size one more: FAILS the sizes alone", failed(mut((m["toc"] + 8, 0x01))), ["size"])
    t("A4 (a): one trailing byte past the main app's payload: FAILS the sizes alone", failed(out + b"\0"), ["size"])
    t("A4 (a): the file 16 bytes short: FAILS the sizes, the CRC-32Cs and the preamble CRC-32", failed(out[:-16]),
      ["crc32c", "pre_crc", "size"])
    t("A4 (a): the preamble's top byte 0x04 cleared, the CRC-32Cs recomputed: FAILS the top byte alone",
      failed(mut((pay + 3, 0x04), fix=True)), ["top"])
    t("A4 (a): the header code with zlib's CRC-32 in place of the CRC-32C does not reproduce the stock image's values: "
      "FAILS the proof", "stock" in failed(out, lambda b: zlib.crc32(b) & 0xFFFFFFFF), True)
    # A4 (b): step 6's classes, by file offset
    rows, outside, stale = classify_patches(spec["patches"], stock)
    t("A4 (b): the committed patch set: nothing outside the code but the six named fields, each written once, and one "
      "append", (outside, stale, sum(1 for c, _ in rows if c == "append")), ([], [], 1))
    t("A4 (b): listed in file order", [p["offset"] for _, p in rows], sorted(p["offset"] for p in spec["patches"]))
    t("A4 (b): the list reversed: the same classes in the same order", classify_patches(spec["patches"][::-1], stock)[0], rows)
    def op(off, n, desc): return {"offset": off, "old": stock[off:off + n].hex(), "new": bytes(x ^ 0xFF for x in stock[off:off + n]).hex(), "desc": desc}
    boot = next(c for c in comps if c["name"] == "ota/s200_bootloader.bin")
    plant = op(boot["off"] + 128 + 0x100, 4, f"[{boot['i']}] {boot['name']} preamble crc32")
    t("A4 (b): a patch in the boot program's payload whose description says 'preamble crc32' (the old rule printed it "
      "'metadata'): OUTSIDE", classify_patches(spec["patches"] + [plant], stock)[1:], ([plant], []))
    code = next(p for c, p in rows if c == "code")
    t("A4 (b): a code site whose description says 'component crc32c' stays a code site (the old rule made it 'metadata')",
      [c for c, p in classify_patches([dict(code, desc="component crc32c")], stock)[0]], ["code"])
    plant = op(pay + 8, 4, "main-app preamble word 2")
    t("A4 (b): a patch at the preamble's word 2 (payload+8): OUTSIDE",
      classify_patches(spec["patches"] + [plant], stock)[1:], ([plant], []))
    fields = {k: o for o, k in outside_fields(stock).items()}
    narrow = [dict(p, old=p["old"][:4], new=p["new"][:4]) if p["offset"] == fields["toc_size"] else p for p in spec["patches"]]
    t("A4 (b): the TOC size's patch 2 bytes wide in place of 4: OUTSIDE, and the field not written",
      [len(classify_patches(narrow, stock)[1]), classify_patches(narrow, stock)[2]], [1, ["toc_size"]])
    t("A4 (b): the preamble CRC-32's patch removed: the field not written",
      classify_patches([p for p in spec["patches"] if p["offset"] != fields["pre_crc"]], stock)[1:], ([], ["pre_crc"]))
    twice = spec["patches"] + [p for p in spec["patches"] if p["offset"] == fields["pre_crc"]]
    t("A4 (b): the preamble CRC-32's patch twice: the field not written exactly once",
      classify_patches(twice, stock)[2], ["pre_crc"])
    named = {k: v for k, v in NAMED_OUTSIDE_CODE.items() if k != "pre_crc"}
    t("A4 (b): 'pre_crc' left out of the named list: its patch is OUTSIDE",
      [p["offset"] for p in classify_patches(spec["patches"], stock, named)[1]], [fields["pre_crc"]])
    plant = {"offset": len(stock) - 4, "old": "", "new": "00000000", "desc": "append injected blobs to main-app payload"}
    t("A4 (b): an append that does not start at the payload's end: OUTSIDE",
      classify_patches(spec["patches"] + [plant], stock)[1:], ([plant], []))

# C2 F2: the input hook as clang 22 lays it out in the candidate (2026-11-18), and plants of the exit check's failures.
HOOK_BASE = [
    (0x0, "push", "{r4, r5, r7, lr}"), (0x2, "movw", "r2, #0x1004"), (0x6, "movw", "r3, #0x6270"), (0xa, "movt", "r2, #0xe000"),
    (0xe, "movt", "r3, #0x202a"), (0x12, "ldr", "r2, [r2]"), (0x14, "ldr", "r5, [r3]"), (0x16, "mov", "r3, r5"),
    (0x18, "bfc", "r3, #2, #21"), (0x1c, "cmp.w", "r3, #0x20000000"), (0x20, "bne", "0x56 <damage_input_hook+0x56>"),
    (0x22, "ldr", "r3, [r5]"), (0x24, "movw", "r4, #0xee6e"), (0x28, "movt", "r4, #0xc0ff"), (0x2c, "cmp", "r3, r4"),
    (0x2e, "bne", "0x56 <damage_input_hook+0x56>"), (0x30, "movw", "r4, #0x4a34"), (0x34, "movw", "r3, #0x1830"),
    (0x38, "movt", "r4, #0x2007"), (0x3c, "ldr", "r3, [r5, r3]"), (0x3e, "ldr", "r4, [r4]"), (0x40, "subs", "r3, r3, r4"),
    (0x42, "cmp", "r3, #0x0"), (0x44, "bgt", "0x56 <damage_input_hook+0x56>"), (0x46, "mov", "r4, r0"), (0x48, "mov", "r0, r5"),
    (0x4a, "mov", "r5, r1"), (0x4c, "mov", "r1, r4"), (0x4e, "bl", "0x64 <damage_input_fire>"), (0x52, "mov", "r0, r4"),
    (0x54, "mov", "r1, r5"), (0x56, "movw", "r2, #0x2d87"), (0x5a, "movt", "r2, #0x44"), (0x5e, "pop.w", "{r4, r5, r7, lr}"),
    (0x62, "bx", "r2")]
def _hook(edit):
    rows = list(HOOK_BASE)
    for at, new in edit:
        k = next(j for j, x in enumerate(rows) if x[0] == at)
        rows[k:k + 1] = new
    return rows
# C2 F2's fix round: the hook with the counter read inside the context test, as clang 22 shrink-wraps it (the push only on
# the context path; the no-context path tail-calls with no frame)
HOOK_SHRINK = [
    (0x0, "movw", "r2, #0x6270"), (0x4, "movt", "r2, #0x202a"), (0x8, "ldr.w", "r12, [r2]"), (0xc, "mov", "r2, r12"),
    (0xe, "bfc", "r2, #2, #21"), (0x12, "cmp.w", "r2, #0x20000000"), (0x16, "bne", "0x76 <damage_input_hook+0x76>"),
    (0x18, "ldr.w", "r2, [r12]"), (0x1c, "movw", "r3, #0xee6e"), (0x20, "movt", "r3, #0xc0ff"), (0x24, "cmp", "r2, r3"),
    (0x26, "bne", "0x76 <damage_input_hook+0x76>"), (0x28, "movw", "r3, #0x4a34"), (0x2c, "movw", "r2, #0x1830"),
    (0x30, "movt", "r3, #0x2007"), (0x34, "ldr.w", "r2, [r12, r2]"), (0x38, "ldr", "r3, [r3]"), (0x3a, "subs", "r2, r2, r3"),
    (0x3c, "cmp", "r2, #0x0"), (0x3e, "bgt", "0x76 <damage_input_hook+0x76>"), (0x40, "push", "{r4, r5, r7, lr}"),
    (0x42, "movw", "r2, #0xedfc"), (0x46, "movt", "r2, #0xe000"), (0x4a, "ldr", "r2, [r2]"), (0x4c, "mov", "r4, r0"),
    (0x4e, "lsls", "r2, r2, #0x7"), (0x50, "movw", "r2, #0x1000"), (0x54, "movt", "r2, #0xe000"), (0x58, "itte", "mi"),
    (0x5a, "ldrmi", "r0, [r2]"), (0x5c, "andmi", "r3, r0, #0x1"), (0x60, "movpl", "r3, #0x0"), (0x62, "ldr", "r2, [r2, #0x4]"),
    (0x64, "mov", "r5, r1"), (0x66, "mov", "r0, r12"), (0x68, "mov", "r1, r4"), (0x6a, "bl", "0x80 <damage_input_fire>"),
    (0x6e, "mov", "r0, r4"), (0x70, "mov", "r1, r5"), (0x72, "pop.w", "{r4, r5, r7, lr}"), (0x76, "movw", "r2, #0x2d87"),
    (0x7a, "movt", "r2, #0x44"), (0x7e, "bx", "r2")]
def _shrink(edit):
    rows = list(HOOK_SHRINK)
    for at, new in edit:
        k = next(j for j, x in enumerate(rows) if x[0] == at)
        rows[k:k + 1] = new
    return rows
# C4 FXa: hand-laid objects for step 4's second reader (llvm-objdump -dr --no-show-raw-insn's text; the first is C4's
# head at the PULSE post, object offsets 0x18972..0x1897e, run 0x007ACC96..0x007ACCA2; the literal-pool forms as clang
# lays them out — -Oz's `ldr r1, [pc, #0x0]; bx r1` with its word after the branch — with the load moved to an address
# that is not a multiple of 4, so Align(pc, 4) decides which word is read). (name, text, {object offset: word}, (FAILS,
# the sorted (target, form) pairs read)); the stock main app's code is 0x00438000..0x00794324 (C4's head, step 4).
def _fn(name, rows): return step8_text([(name, rows)])
_POST = [(0x18972, "movw", "r1, #0x3ff7"), (0x18976, "mov", "r0, r7"), (0x18978, "movt", "r1, #0x47"), (0x1897c, "blx", "r1"),
         (0x1897e, "ldr", "r0, [sp, #0x28]")]
_LIT = ("00000000 <lit>:\n       0:      \tpush\t{r4, lr}\n       2:      \tmov\tr4, r0\n       4:      \tnop\n"
        "       6:      \tldr\tr1, [pc, #0x8]          @ 0x10 <lit+0x10>\n       8:      \tmov\tr0, r4\n"
        "       a:      \tblx\tr1\n       c:      \tpop\t{r4, pc}\n       e:      \tnop\n      10: f6 3f 47 00  \t.word\t0x00473ff6\n")
THUMB_PLANTS = [
    ("the PULSE post as C4 lays it out (a split pair, mov r0, r7 between)", _fn("damage_engine_thread", _POST), {},
     (False, [(0x00473FF7, "split movw/movt")])),
    ("the post with bit 0 cleared (movw r1, #0x3ff6): openCFW's reader does not see it", _fn("damage_engine_thread",
     [(0x18972, "movw", "r1, #0x3ff6")] + _POST[1:]), {}, (True, [(0x00473FF6, "split movw/movt")])),
    ("the adjacent triple with bit 0 cleared (openCFW's own form)", _fn("adj", [(0x0, "movw", "r1, #0x3ff6"),
     (0x4, "movt", "r1, #0x47"), (0x8, "bx", "r1")]), {}, (True, [(0x00473FF6, "adjacent movw/movt")])),
    ("a literal-pool word, bit 0 set", _LIT, {0x10: 0x00473FF7}, (False, [(0x00473FF7, "literal-pool word")])),
    ("a literal-pool word with bit 0 cleared", _LIT, {0x10: 0x00473FF6}, (True, [(0x00473FF6, "literal-pool word")])),
    ("an unrelated write between the pair (mov r1, r5): not taken for a target", _fn("between", [(0x0, "movw", "r1, #0x3ff6"),
     (0x4, "mov", "r1, r5"), (0x6, "movt", "r1, #0x47"), (0xa, "blx", "r1")]), {}, (False, [])),
    ("two paths to one movt, the far one with bit 0 clear (openCFW's reader sees only the near triple)", _fn("paths",
     [(0x0, "cmp", "r0, #0x0"), (0x2, "bne", "0xe <paths+0xe>"), (0x4, "movw", "r1, #0x3ff6"), (0x8, "b", "0x12 <paths+0x12>"),
      (0xa, "nop", ""), (0xc, "nop", ""), (0xe, "movw", "r1, #0x3ff7"), (0x12, "movt", "r1, #0x47"), (0x16, "blx", "r1")]), {},
     (True, [(0x00473FF6, "split movw/movt"), (0x00473FF7, "split movw/movt")])),
    ("a hoisted constant plus an offset (seq_tick's form on C4's head: add.w r3, r12, #0x1c4 -> 0x00502c89)", _fn("hoist",
     [(0x0, "movw", "r12, #0x2ac5"), (0x4, "movt", "r12, #0x50"), (0x8, "add.w", "r3, r12, #0x1c4"), (0xc, "blx", "r3")]), {},
     (False, [(0x00502C89, "constant plus offset")])),
    ("the same offset made even (#0x1c5)", _fn("hoist", [(0x0, "movw", "r12, #0x2ac5"), (0x4, "movt", "r12, #0x50"),
     (0x8, "add.w", "r3, r12, #0x1c5"), (0xc, "blx", "r3")]), {}, (True, [(0x00502C8A, "constant plus offset")])),
    ("a constant target outside the stock code (0x20001001, bit 0 set)", _fn("ram", [(0x0, "movw", "r1, #0x1001"),
     (0x4, "movt", "r1, #0x2000"), (0x8, "blx", "r1")]), {}, (True, [(0x20001001, "adjacent movw/movt")])),
]

HOOK_PLANTS = [
    ("the hook as built", HOOK_BASE, None),
    ("the hook shrink-wrapped (the fix round's form)", HOOK_SHRINK, None),
    # its frameless path made to call before the tail call: lr no longer the caller's
    ("a call on the frameless path", _shrink([(0x76, [(0x76, "bl", "0x80 <damage_input_fire>"), (0x78, "movw", "r2, #0x2d87")])]),
     "the frame is not released"),
    # the push kept on one path only past the pop: the context path's pop dropped
    ("the context path's pop dropped", _shrink([(0x72, [(0x72, "nop", "")])]), "the frame is not released"),
    # an early `return 0` when the length is 0, ahead of the stock call (the spec's plant)
    ("a planted early return", _hook([(0x2, [(0x2, "cbnz", "r1, 0x5 <damage_input_hook+0x5>"), (0x3, "pop", "{r4, r5, r7, pc}"),
                                            (0x5, "movw", "r2, #0x1004")])]), "a return"),
    # the record handed on is the context, not the record (the restore of r0 dropped)
    ("r0 not restored after the fire", _hook([(0x52, [(0x52, "nop", "")])]), "r0 is not the entry's r0"),
    # the length handed on is another value
    ("r1 changed", _hook([(0x54, [(0x54, "movs", "r1, #0xa")])]), "r1 is not the entry's r1"),
    # the frame kept: the tail call made with lr still pushed
    ("the frame not released", _hook([(0x5e, [(0x5e, "pop.w", "{r4, r5, r7}")])]), "the frame is not released"),
    # another target
    ("a tail call of another address", _hook([(0x56, [(0x56, "movw", "r2, #0x2d89")])]), "not 0x00442d87"),
    # the dispatcher called, then a return
    ("the dispatcher called, not tail-called", _hook([(0x5e, [(0x5e, "blx", "r2"), (0x60, "pop", "{r4, r5, r7, pc}")]),
                                                      (0x62, [])]), "a return"),
]

if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:] == ["--selftest"] else main(sys.argv[1:]))
