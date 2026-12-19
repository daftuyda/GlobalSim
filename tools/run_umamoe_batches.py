"""Run a packaged synthetic queue through the visible simulator with Playwright."""
import argparse
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urldefrag

from compare_umamoe import read_export, read_plan, require, validate, write_compact
from compare_umamoe_summaries import validate_summary
from umamoe_batches import OLD_HELPER, SITE, adapt, encode, jobs

# Use the extension's UI adapter and state machine directly. A dedicated
# Playwright profile has no activeTab grant from the toolbar. This controller
# accepts only the prepared field, one run and one subsequent report download.
CONTROLLER = """() => {
  const module = {exports: {}};
  __HELPER__
  const view = module.exports.createDomView(window);
  let job, token, state = 'idle', reason = '';
  view.send = async message => {
    if (message.jobId !== job.id || message.token !== token) return {ok:false};
    const event = message.event;
    if (event === 'failure') {
      state = 'failed';
      reason = message.reason;
    } else if (event === 'verification_required' && state === 'running') {
      state = 'verification';
    } else if (event === 'prepared' && state === 'preparing') {
      state = 'prepared';
    } else if (event === 'run_requested' && message.automatic && state === 'authorized') {
      state = 'running';
      return {ok:true, runAllowed:true};
    } else if (event === 'ready_to_download' && ['running','verification'].includes(state)) {
      state = 'downloading';
      return {ok:true, downloadAllowed:true};
    } else return {ok:false};
    return {ok:true};
  };
  const helper = module.exports.createHelper(view);
  return {
    status() {
      return {state, reason, verification: view.verificationPrompt(), blocker: view.blocker()};
    },
    async prepare(args) {
      if (state !== 'idle') throw new Error('Already prepared');
      job = args.job;
      token = args.token;
      state = 'preparing';
      return await helper.prepare(job, token);
    },
    async start() {
      if (state !== 'prepared') throw new Error('No prepared job');
      state = 'authorized';
      return await helper.startRun(job.id, token);
    }
  };
}"""


def controller(page, ext):
    require(urldefrag(page.url).url == SITE, "Select the simulator page")
    js = (ext / "helper.js").read_text(encoding="utf-8")
    require(js.count("})(globalThis);") == 1, "Unexpected content script")
    # Keep the exported functions in a closure, with no global page bindings.
    return page.evaluate_handle(CONTROLLER.replace("__HELPER__", js.replace("})(globalThis);", "})({});")))


def status(handle):
    return handle.evaluate("h => h.status()")


def wait_for_setup(page, ext, timeout=900):
    """Leave browser checks and notices for the operator, without clicking them."""
    handle = controller(page, ext)
    deadline = time.monotonic() + timeout
    last = None
    try:
        while True:
            info = status(handle)
            issue = info["blocker"]
            if issue and not issue.startswith("Browser verification"):
                raise ValueError(issue)
            if info["verification"] or issue:
                message = "Complete the site's browser verification in the visible Chromium window."
            elif page.locator("dialog[open]").count():
                message = "Review and close the visible dialog in Chromium."
            else:
                return
            if last != message:
                print(message, flush=True)
                last = message
            require(time.monotonic() < deadline, "Page still needs attention")
            page.wait_for_timeout(1000)
    finally:
        handle.dispose()


def check_export(path, job, *, compact_path=None):
    data = read_export(path)
    require(encode(data["input"]) == encode(job["expectedBody"]["input"]), "Saved input differs")
    validate(data["result"], job["runners"])
    require(data["result"]["runs"] == job["runs"], "Saved sample count differs")
    if compact_path is not None:
        write_compact(compact_path, data["input"], data["result"])
    return data["result"]["engine_build"]


def previous_result(out, job):
    """Check existing reports and stop on ambiguous attempts before opening the site."""
    name = job["id"]
    require(re.fullmatch("[a-z0-9-]{1,80}", name), "Unexpected job name")
    target = out / f"simulation-{name}.json"
    archive = target.with_suffix(".json.gz")
    if target.exists() or archive.exists():
        check_export(target if target.exists() else archive, job)
        return "already verified"
    lock = out / (name + ".started")
    summary = out / "visible" / f"{name}-{job['runs']}.json"
    if summary.exists():
        validate_summary(json.loads(summary.read_bytes()), job)
        if lock.exists():
            receipt = json.loads(lock.read_bytes())
            require(receipt.get("source") == "visible" and receipt["job"] == name
                    and receipt["runs"] == job["runs"] and receipt["seed"] == job["baseSeed"],
                    "Conflicting collection receipt")
        require(not target.with_suffix(".partial").exists(), "Existing partial export needs review")
        return "verified summary only"
    require(not lock.exists(), f"{name} may already have run. Review its export before retrying.")
    require(not target.with_suffix(".partial").exists(), "Existing partial export needs review")
    return None


def collect_one(page, ext, out, job, *, compact=False):
    previous = previous_result(out, job)
    if previous:
        return previous
    name = job["id"]
    target = out / f"simulation-{name}.json"
    lock = out / (name + ".started")
    partial = target.with_suffix(".partial")
    handle = controller(page, ext)
    downloads = []

    def received(download):
        downloads.append(download)

    page.on("download", received)
    try:
        info = status(handle)
        require(not info["blocker"], info["blocker"])
        require(not info["verification"], "Complete the site's browser check first.")
        result = handle.evaluate("(h,args) => h.prepare(args)", {"job": job, "token": secrets.token_hex(16)})
        require(result["ok"], result.get("reason", "Unable to prepare the field"))
        # Commit before starting. An interrupted attempt cannot silently run twice.
        with lock.open("x", encoding="utf-8") as journal:
            journal.write(json.dumps(dict(started=time.time(), job=name, seed=job["baseSeed"])))
        result = handle.evaluate("h => h.start()")
        require(result["ok"], result.get("reason", "Unable to start the field"))
        end = time.monotonic() + 900
        notified = False
        while not downloads:
            info = status(handle)
            require(info["state"] != "failed", info["reason"])
            if info["verification"] and not notified:
                print("Complete the visible verification in Chromium.", flush=True)
                notified = True
            require(time.monotonic() < end, "Download timed out")
            page.wait_for_timeout(500)
        require(len(downloads) == 1 and status(handle)["state"] == "downloading", "Unexpected download")
        download = downloads[0]
        require(re.fullmatch(r"simulation--?\d+\.json", download.suggested_filename)
                and download.url.startswith("blob:https://uma.moe/"), "Unexpected download source")
        download.save_as(partial)
        archive = target.with_suffix(".json.gz") if compact else None
        build = check_export(partial, job, compact_path=archive)
        if compact:
            # Only the staging file created above, after the gzip read-back.
            partial.unlink()
        else:
            partial.rename(target)
        download.delete()  # Only the temporary Playwright copy, after verification.
        return "verified " + build[:16]
    finally:
        page.remove_listener("download", received)
        handle.dispose()


def collect(page, ext, out, selected, *, compact=False):
    out.mkdir(parents=True, exist_ok=True)
    for job in selected:
        if (out / "STOP").exists():
            print("Stopped before the next field.", flush=True)
            break
        last = max((f.stat().st_mtime for f in out.glob("*.started")), default=0)
        if last + 10 > time.time():
            page.wait_for_timeout((last + 10 - time.time()) * 1000)
        if previous_result(out, job) is None:
            wait_for_setup(page, ext)
        if (out / "STOP").exists():
            print("Stopped before the next field.", flush=True)
            break
        print(job["id"], collect_one(page, ext, out, job, compact=compact), flush=True)


def checked_jobs(ext, source=OLD_HELPER):
    for name, data in adapt(source).items():
        require((ext / name).read_bytes() == data, "Package differs from the reviewed helper")
    selected = list(read_plan(ext).values())
    require(bool(selected), "Empty package")
    expected = list(jobs(selected[0]["runs"], len(selected) > 20))
    require(selected == expected, "Package is not the synthetic skill queue")
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--source", type=Path, default=OLD_HELPER)
    parser.add_argument("--chromium", type=Path)
    parser.add_argument("--run", action="store_true", help="Start the approved queue in a dedicated visible browser")
    parser.add_argument("--compact", action="store_true",
                        help="Keep only comparison data for new downloads, in .json.gz files")
    args = parser.parse_args()
    ext = args.extension.resolve()
    selected = checked_jobs(ext, args.source)
    print(len(selected), "validated fields")
    pending = []
    for job in selected:
        state = previous_result(args.out, job)
        if state is None:
            pending.append(job)
        else:
            print(job["id"], state)
    print(len(pending), "pending fields")
    if not args.run or not pending or (args.out / "STOP").exists():
        return
    from playwright.sync_api import sync_playwright
    args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(ext.parent / "chromium-profile"), headless=False, accept_downloads=True,
            executable_path=str(args.chromium.resolve()) if args.chromium else None,
            downloads_path=str(args.out.resolve()), viewport=dict(width=1350, height=900))
        try:
            page = ctx.pages[0]
            page.goto(SITE, wait_until="domcontentloaded")
            page.locator("#race-seed").wait_for(timeout=60000)
            collect(page, ext, args.out, pending, compact=args.compact)
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
