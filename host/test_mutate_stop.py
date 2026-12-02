#!/usr/bin/env python3
"""Does `tools/mutate.py` end every process of a running gate when it is stopped?

Context: a personal device, the published patch method, display-rendering work; this checks an offline measuring tool and
touches no patch source, no image and no device.

    python3 host/test_mutate_stop.py                              # under a shell that runs `timeout`
    python3 host/test_mutate_stop.py --wrap "LIMITER 6 120"       # under the machine's limit wrapper, as a sweep is run

A `timeout` that a wrapper's shell starts makes a process group of its own, so ending the gate's group leaves it and the
command running (AFX-3; `timeout` run directly as the wrapper leads the session and shows nothing). Four cases,
each a real `tools/mutate.py` whose first gate is a stand-in that holds two processes: SIGTERM, SIGINT, SIGTERM repeated
until the tool has ended, and a budget's expiry. Measured by SESSION id after the tool has ended: no live process of the
gate's session, the temporary copy removed, the exit status. This check signals the tool it started (its own unreaped child)
and, when the tool left some, the processes it recorded in the gate's session while the gate was held: each by a pidfd, its
session id and start time read again at that moment; nothing is ever chosen by a name or a command line.
"""
import argparse, os, pathlib, signal, subprocess, sys, tempfile, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOLD = '''import os, subprocess, sys, time
subprocess.Popen(["sleep", "110"])
p = os.environ["MUTATE_STOP_HELD"]
open(p + ".new", "w").write(str(os.getsid(0)))
os.rename(p + ".new", p)
time.sleep(110)
'''
WRAP = '#!/bin/sh\ntimeout -k 5 120 "$@"\nexit $?\n'          # the default wrapper: a limit wrapper's shape


def stat(pid):
    """(state, parent, session, start time) from /proc/<pid>/stat, or None when the process has ended."""
    try:
        f = pathlib.Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return f[0].decode(), int(f[1]), int(f[3]), int(f[19])


def members(sid):
    """{pid: start time} of the live processes (no zombie) whose session id is `sid`."""
    found = ((int(d), stat(int(d))) for d in os.listdir("/proc") if d.isdigit())
    return {pid: s[3] for pid, s in found if s and s[0] not in "ZX" and s[2] == sid}


def end_recorded(recorded, sid):
    for pid, start in recorded.items():
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            continue
        try:
            s = stat(pid)
            if s and s[2] == sid and s[3] == start: signal.pidfd_send_signal(fd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        finally:
            os.close(fd)


def until(what, seconds=60, pause=0.01):
    """The bound only fails a case."""
    end = time.monotonic() + seconds
    while not what():
        if time.monotonic() > end: return False
        time.sleep(pause)
    return True


def case(name, wrap, want):
    with tempfile.TemporaryDirectory(prefix="mutate-stop-") as td:
        d = pathlib.Path(td); (d / "tmp").mkdir(); (d / "vectors").mkdir(); (d / "hold.py").write_text(HOLD)
        if not wrap:
            wrap = str(d / "wrap.sh"); (d / "wrap.sh").write_text(WRAP); (d / "wrap.sh").chmod(0o755)
        held, recorded, sid = d / "held", {}, 0
        m = subprocess.Popen([sys.executable, "-B", str(ROOT / "tools" / "mutate.py"), "--file", "damage_effects.c", "--only", "check",
                              "--limit", "1", "--tmp", str(d / "tmp"), "--budget", "3" if name == "budget" else "100",
                              "--wrap", f"{wrap} {sys.executable} {d / 'hold.py'}"],
                             stdout=open(d / "out", "w"), stderr=subprocess.STDOUT, start_new_session=True,
                             env=dict(os.environ, MUTATE_STOP_HELD=str(held), DAMAGE_VECTORS=str(d / "vectors")))
        try:
            if not until(lambda: held.exists() or m.poll() is not None) or not held.exists():
                return [f"the stand-in gate did not start: {(d / 'out').read_text()[-300:]}"]
            sid = int(held.read_text()); leader = stat(sid)
            recorded = members(sid)
            if not leader or leader[1] != m.pid or leader[2] != sid or len(recorded) < 3:
                recorded = {}
                return [f"session {sid} is not one this tool's gate leads (leader {leader}, the tool {m.pid})"]
            if name in ("SIGTERM", "SIGTERM repeated"): m.send_signal(signal.SIGTERM)
            if name == "SIGINT": m.send_signal(signal.SIGINT)
            def ended():
                if name == "SIGTERM repeated": m.send_signal(signal.SIGTERM)
                return m.poll() is not None
            # repeated: every half millisecond, well under one listing of /proc, so a stop always lands in the ending
            if not until(ended, pause=0.0005 if name == "SIGTERM repeated" else 0.01): return ["the tool had not ended after 60 s"]
            bad, left = [], members(sid)
            if left: bad.append(f"{len(left)} of the gate's {len(recorded)} processes left running in its session")
            if any((d / "tmp").iterdir()): bad.append("the temporary copy was left")
            if m.returncode != want: bad.append(f"exit {m.returncode}, not {want}")
            print(f"      {name}: session of {len(recorded)} held; {len(left)} left; exit {m.returncode}")
            return bad
        finally:
            if m.poll() is None: m.kill()
            m.wait()
            end_recorded(recorded, sid)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wrap", help="the command the gate runs under (default: a shell script that runs `timeout -k 5 120`)")
    a = ap.parse_args()
    signal.signal(signal.SIGINT, signal.default_int_handler)   # a background shell ignores it, and the tool would inherit that
    fails = 0
    for name, want in (("SIGTERM", 143), ("SIGINT", 130), ("SIGTERM repeated", 143), ("budget", 2)):
        bad = case(name, a.wrap, want)
        fails += bool(bad)
        print(f"{'FAIL' if bad else 'PASS'}  a gate under `{a.wrap or 'sh: timeout -k 5 120'}`, stopped by {name}: nothing of its session is left"
              + (": " + "; ".join(bad) if bad else ""), flush=True)
    print("RESULT: all pass" if not fails else f"RESULT: {fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
