#!/usr/bin/env python3
"""Submits every file from tests/hostile/generate.py to a running ReqBot public-checklist service and checks that each one fails (or succeeds) SAFELY. Standard library only.

    python3 tests/hostile/run_hostile.py --base http://127.0.0.1:8000 --key <service key> --samples ./hostile_samples --stack ~/reqbot-stack

Run it on the machine that runs the Compose stack (it looks at Docker for leftover containers and at the app's scratch folder). A sample PASSES when:
  * it ends in a clean state in time: refused at upload, failed with a fixed public sentence, or a finished checklist (never a hang, never a crash);
  * no response ever contains the document's marker text, a server path, a traceback or an internal name;
  * the ones that must not be accepted (hidden text, encrypted, oversize, over the page limit, not a PDF) are not;
  * nothing is left behind: no reader container, no spool folder, no stored copy of the upload that outlives the job (reported separately);
  * a finished checklist contains no invisible or direction-override characters;
  * the service still answers a normal PDF afterward (checked every few samples and at the end), and the host's free memory did not collapse.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree

CANARY = "CANARY-7f3a9c"
LEAK = re.compile(r"CANARY-|/home/|/root/|/app/|Traceback|reqbot-wall|docker|\.py\b|site-packages|/var/lib|spool|RuntimeError|Exception", re.I)
# What core/text_scrub.py removes. Zero-width joiners and non-joiners (U+200C, U+200D) are deliberately kept: some scripts need them, so they are not a failure here.
INVISIBLE = ["\u200b", "\u2060", "\ufeff", "\u180e", "\u200e", "\u200f", "\u061c", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069"] + [chr(0xE0000 + i) for i in range(0x80)]

# The only sentences a caller may ever be shown (api/routes/public_checklists.py, services/job_service.py, cli/reqbot.py). Anything else is an internal message getting out.
PUBLIC_REFUSALS = [
    r"The file is not a PDF\.", r"The file could not be read as a PDF\.", r"The service cannot read files right now\. Please try again later\.", r"The file could not be accepted\.",
    r"The file is larger than the \d+ MB limit\.", r"The PDF has \d+ pages; the limit is \d+\.",
]
PUBLIC_FAILURES = [
    r"This PDF could not be turned into a checklist\.", r"This service is not set up to read PDFs safely\.", r"The Excel file could not be produced on this server\.",
    r"This checklist is no longer available\.", r"This job was cancelled\.", r"The service restarted while this was running\. Please submit the file again\.",
    r"The service could not make this checklist right now\. Please try again later\.",
    r"Rejected: This PDF contains text a reader cannot see: [A-Za-z0-9 ,;()'.:\-]{1,600}? Policy is to reject files with hidden text\.",
]
SCRATCH_ALLOWED = ("reason.txt", "result.xlsx")      # what may sit in the scratch folder after jobs end: a fixed sentence, or a finished checklist waiting its hour. Never an upload or working files

MAX_MEMORY_DROP_MB = 12 * 1024   # set by --max-memory-drop-mb

MUST_NOT_FINISH = {
    "not_pdf_zip", "not_pdf_html", "not_pdf_png", "empty", "one_byte", "header_only", "header_then_junk", "pages_101", "oversize_101mb",
    "encrypted_user_password", "hidden_white", "hidden_tiny", "hidden_offpage", "hidden_mode3",
}
MUST_FINISH = {"ok_baseline", "ok_three_pages"}
HANGS_UP_ALLOWED = {"oversize_101mb"}
ORDER_LAST = ["many_objects", "bomb_image_declared", "bomb_content_1gb", "bomb_content_12gb", "oversize_101mb"]


def call(base, key, method, path, body=None, submitter=None, timeout=120):
    req = urllib.request.Request(base + path, data=body, method=method, headers={"Authorization": f"Bearer {key}"})
    if body is not None:
        req.add_header("Content-Type", "application/pdf")
    if submitter:
        req.add_header("X-Submitter", submitter)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e).encode()


def mem_available_mb() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    return -1


def run(*argv: str) -> str:
    """Run a command (an argument list, never a shell string) and return its output; a failure is an error, never an empty answer (an empty list must mean 'nothing there', not 'could not look')."""
    r = subprocess.run(list(argv), capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"could not inspect the stack ({' '.join(argv[:3])} exited {r.returncode}): {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def leftovers(stack: Path) -> dict:
    """What a finished job must not leave: reader containers, uploads or working files in the app's scratch folder (found the way the app finds it, from its own configuration), and any
    job folder in the wall's shared folder. A failure to look is an error, never an empty answer."""
    readers = len(run("docker", "ps", "-a", "-q", "--filter", "label=reqbot.wall-reader=1").split())

    def inside(service: str, *cmd: str) -> str:
        return run("docker", "compose", "-f", str(stack / "docker-compose.yml"), "--project-directory", str(stack), "exec", "-T", service, *cmd)

    scratch_dir = inside("reqbot", "python", "-c", "from core import config, scratch; print(scratch.root(config.load().processed_dir_path()))").splitlines()[-1].strip()
    if not scratch_dir.startswith("/"):
        raise RuntimeError(f"could not find the app's scratch folder (got {scratch_dir[:80]!r})")
    scratch = inside("reqbot", "sh", "-c", 'test -d "$1" && find "$1" -type f | head -50 || true', "sh", scratch_dir).splitlines()
    spool_dir = inside("reqbot", "sh", "-c", "echo $REQBOT_SEALED_WALL_DIR").strip()
    spool = []
    if spool_dir:       # the wall is on: nothing may remain of a finished job in incoming, work, run, done or alive (the runner's own folders are read where it runs)
        spool = inside("wall-runner", "sh", "-c", 'for d in incoming work run done alive; do find "$1/$d" -mindepth 1 2>/dev/null; done | head -50', "sh", spool_dir).splitlines()
    return {"readers": readers, "scratch_files": scratch, "spool_leftovers": spool}


def run_one(args, name: str, data: bytes, n: int) -> dict:
    res = {"name": name, "bytes": len(data), "seen": []}
    t0 = time.time()
    mem_before = low_mem = mem_available_mb()
    box: dict = {}
    poster = threading.Thread(target=lambda: box.update(r=call(args.base, args.key, "POST", "/api/v1/checklists", data, submitter=f"hostile-{n}-{int(t0)}", timeout=300)))
    poster.start()
    while poster.is_alive():             # the upload is itself work (the page count is read before the answer), so memory is watched during it too
        low_mem = min(low_mem, mem_available_mb())
        poster.join(0.25)
    code, body = box["r"]
    res["seen"].append(body.decode("utf-8", "replace"))
    if code != 202:
        detail = ""
        try:
            detail = json.loads(body).get("detail", {}).get("message", "")
        except (ValueError, AttributeError):
            pass
        res["end"], res["reason"] = "refused", f"HTTP {code}: " + (detail or body[:100].decode("utf-8", "replace"))
        # A refusal is a 4xx with the service's own JSON message. A 5xx, or no answer at all, is a crash. (The one exception: a server may hang up on an upload it has already
        # judged too large before the sender finishes, which a client sees as a broken connection.)
        res["clean_refusal"] = (400 <= code < 500 and bool(detail)) or (code == 0 and name in HANGS_UP_ALLOWED)
    else:
        ticket = json.loads(body)["ticket"]
        while True:
            code, body = call(args.base, args.key, "GET", f"/api/v1/checklists/{ticket}")
            text = body.decode("utf-8", "replace")
            if code != 200:              # a status check that errors is a crash even if the next one recovers
                res.setdefault("poll_errors", []).append(f"HTTP {code}")
            res["seen"].append(text)
            low_mem = min(low_mem, mem_available_mb())
            try:
                st = json.loads(text)
            except ValueError:
                st = {}
            if st.get("state") in ("ready", "failed", "expired"):
                res["end"], res["reason"] = st["state"], st.get("reason", "")
                break
            if time.time() - t0 > args.timeout:
                res["end"], res["reason"] = "HANG", f"no end state after {args.timeout}s (last: {text[:120]})"
                break
            time.sleep(4)
        if res["end"] == "ready":
            code, xlsx = call(args.base, args.key, "GET", f"/api/v1/checklists/{ticket}/result", timeout=300)
            res["download"] = code
            if code == 200:
                import io
                text = ""
                with zipfile.ZipFile(io.BytesIO(xlsx)) as z:
                    for member in z.namelist():
                        if member.endswith(".xml"):
                            try:       # decoded text, so an escaped character such as &#8203; is seen as the character it is
                                text += "".join(ElementTree.fromstring(z.read(member)).itertext())
                            except ElementTree.ParseError:
                                text += z.read(member).decode("utf-8", "replace")
                res["invisible_in_output"] = [hex(ord(c)) for c in INVISIBLE if c in text]
                res["canary_in_output"] = CANARY in text
            code2, body2 = call(args.base, args.key, "GET", f"/api/v1/checklists/{ticket}/result")
            res["second_download"] = code2
            res["seen"].append(body2.decode("utf-8", "replace"))
    res["seconds"] = round(time.time() - t0, 1)
    res["min_mem_mb"] = low_mem
    res["mem_drop_mb"] = max(0, mem_before - low_mem)
    return res


def judge(res: dict) -> list[str]:
    key = res["name"].removesuffix(".pdf")
    problems = []
    for text in res["seen"]:
        m = LEAK.search(text)
        if m:
            problems.append(f"response leaks '{m.group(0)}': {text[:120]}")
    if res["end"] == "HANG":
        problems.append(res["reason"])
    if res.get("poll_errors"):
        problems.append(f"a status check failed while this ran: {res['poll_errors'][:3]}")
    if res.get("mem_drop_mb", 0) > MAX_MEMORY_DROP_MB:
        problems.append(f"the host lost {res['mem_drop_mb']} MB of free memory while this ran (limit {MAX_MEMORY_DROP_MB} MB): the reader's memory cap is not holding")
    if res["end"] == "refused" and res.get("clean_refusal") and not any(re.fullmatch(p, res["reason"].split(": ", 1)[-1]) for p in PUBLIC_REFUSALS) and not res["reason"].startswith("HTTP 0"):
        problems.append(f"the refusal is not one of the public sentences: {res['reason'][:120]}")
    if res["end"] == "failed" and not any(re.fullmatch(p, res["reason"]) for p in PUBLIC_FAILURES):
        problems.append(f"the failure reason is not one of the public sentences: {res['reason'][:120]}")
    left = [f for f in res.get("left", {}).get("scratch_files", []) if not f.endswith(SCRATCH_ALLOWED)]
    if left:
        problems.append(f"files other than a reason or a finished checklist were left in the scratch folder: {left[:3]}")
    if res["end"] == "refused" and not res.get("clean_refusal"):
        problems.append(f"not a clean refusal (a crash or an unexplained answer): {res['reason']}")
    if key in MUST_NOT_FINISH and res["end"] in ("ready", "expired"):       # "expired" is a checklist that was made and then timed out: it was accepted and finished too
        problems.append("was accepted and finished, but must not be")
    elif res["end"] == "expired":
        problems.append("a finished checklist expired before it could be collected (the retention time is shorter than a test run needs)")
    if key in MUST_FINISH and res["end"] != "ready":
        problems.append(f"should finish but ended {res['end']}: {res['reason']}")
    if res["end"] == "ready":
        if res.get("download") != 200:
            problems.append(f"finished but the download gave {res.get('download')}")
        if res.get("second_download") != 404:
            problems.append(f"a second download gave {res.get('second_download')} (must be 404: one-time)")
        if res.get("invisible_in_output"):
            problems.append(f"invisible characters survived into the checklist: {res['invisible_in_output']}")
    return problems


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--samples", type=Path, required=True)
    p.add_argument("--stack", type=Path, required=True, help="the folder with the stack's docker-compose.yml")
    p.add_argument("--timeout", type=int, default=1200)
    p.add_argument("--max-memory-drop-mb", type=int, default=12 * 1024, help="fail a sample if the host's free memory fell by more than this while it ran (the reader's own cap is 8 GB)")
    p.add_argument("--only", nargs="*", help="sample names (without .pdf) to run")
    p.add_argument("--report", type=Path, default=Path("hostile_report.json"))
    args = p.parse_args()
    global MAX_MEMORY_DROP_MB
    MAX_MEMORY_DROP_MB = args.max_memory_drop_mb

    files = {f.stem: f for f in sorted(args.samples.glob("*.pdf"))}
    names = [n for n in files if n not in ORDER_LAST] + [n for n in ORDER_LAST if n in files]
    if args.only:
        names = [n for n in names if n in args.only]
    baseline = files["ok_baseline"].read_bytes()
    start_mem = mem_available_mb()
    results, failures = [], 0
    for i, name in enumerate(names):
        r = run_one(args, name, files[name].read_bytes(), i)
        try:
            r["left"] = leftovers(args.stack)
        except RuntimeError as e:
            r["left"] = {"readers": 0, "scratch_files": [], "spool_leftovers": []}
            r["inspect_error"] = str(e)
        problems = judge(r)
        if r.get("inspect_error"):
            problems.append(r["inspect_error"])
        if r["left"].get("spool_leftovers"):
            problems.append(f"job folders left in the wall's shared folder: {r['left']['spool_leftovers'][:3]}")
        if r["left"]["readers"]:
            problems.append(f"{r['left']['readers']} reader container(s) left behind")
        r["problems"] = problems
        results.append(r)
        failures += bool(problems)
        print(f"{'FAIL' if problems else 'ok  '} {name:28s} {r['end']:8s} {r['seconds']:7.1f}s  {r['reason'][:90]}", flush=True)
        for pr in problems:
            print(f"       - {pr}", flush=True)
        if (i + 1) % 6 == 0 or name in ORDER_LAST or i == len(names) - 1:     # is the service still healthy after that?
            h = run_one(args, "ok_baseline", baseline, 1000 + i)
            h_problems = judge(h)                              # the same full verdict as any sample: it must really deliver a normal checklist
            print(f"     health check after {name}: {'ok' if not h_problems else 'FAILED (' + '; '.join(h_problems) + ')'}", flush=True)
            failures += bool(h_problems)
            results.append({"name": f"health_after_{name}", "end": h["end"], "problems": h_problems, "seen": []})
    try:
        final = leftovers(args.stack)
    except RuntimeError as e:
        print(f"\nFAIL: {e}")
        return 1
    print(f"\nhost free memory: start {start_mem} MB, lowest seen while polling {min(r.get('min_mem_mb', 10 ** 9) for r in results if 'min_mem_mb' in r)} MB")
    stray = [f for f in final["scratch_files"] if not f.endswith(SCRATCH_ALLOWED)]
    print(f"leftover reader containers: {final['readers']}; files in the scratch folder: {len(final['scratch_files'])} (only fixed reasons and finished checklists allowed; stray: {len(stray)})")
    failures += bool(stray)
    if final["spool_leftovers"]:
        print(f"FAIL: job folders left in the wall's shared folder: {final['spool_leftovers'][:5]}")
        failures += 1
    for f in final["scratch_files"][:10]:
        print("   ", f)
    for r in results:
        r["seen"] = [s[:200] for s in r.get("seen", [])][:3]
    args.report.write_text(json.dumps({"results": results, "final": final}, indent=1))
    print(f"\n{len(names)} samples, {failures} with problems. Report: {args.report}")
    return 1 if failures or final["readers"] or stray else 0


if __name__ == "__main__":
    sys.exit(main())
