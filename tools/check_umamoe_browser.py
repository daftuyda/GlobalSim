"""Local exercise of the Chromium adapter. All browser traffic is fulfilled offline."""
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

import run_umamoe_batches as runner
import umamoe_batches as batches

FIXTURE = """<!doctype html>
<div class="race-workspace"><div class="race-main">
<div role="group" aria-label="Race setup" id="editor">
<input id="race-seed"><input id="race-samples">
<div id="rows"></div>
<div class="run-bar" aria-label="Run simulation"><button id="start">Run 2 races</button></div>
</div>
</div></div>
<dialog id="imp" aria-labelledby="title"><h2 id="title">Build code</h2>
<label for="code">Build code</label><input id="code">
<p>This whole tab. Replaces the whole race field with these 9 runners</p>
<button id="load">Load</button></dialog>
<script>
let cur;
const $ = s => document.querySelector(s);
document.body.addEventListener("paste", e => {
  e.preventDefault();
  $('#code').value = e.clipboardData.getData('text/plain');
  $('#imp').showModal();
});
$('#load').onclick = () => {
  cur = window.jobs.find(j => j.code === $('#code').value);
  $('#race-seed').value = cur.baseSeed;
  $('#race-samples').value = cur.runs;
  $('#rows').innerHTML = Array.from({length:9}, (_,i)=>'<article class="runner" data-uma-id="'+i+'">runner</article>').join('') +
    '<p>Loaded the whole race field of 9 runners from a build code.</p>';
  $('#imp').close();
};
$('#start').onclick = () => {
  window.starts=(window.starts||0)+1;
  $('.run-bar').setAttribute('aria-busy','true');
  setTimeout(() => {
    $('.run-bar').setAttribute('aria-busy','false');
    $('#editor').hidden=true;
    $('.race-workspace').classList.add('showing-report');
    $('.race-main').insertAdjacentHTML('beforeend',
      '<section class="simulation-report"><button id="edit">Edit setup</button>'+
      '<details><summary aria-controls="simulation-engine">Engine</summary><div id="simulation-engine">'+
      '<p class="report-note">engine report 2, 2 races</p><button id="dl">Download data</button></div></details></section>');
    $('#edit').onclick = () => {
      $('.simulation-report').remove();
      $('.race-workspace').classList.remove('showing-report');
      $('#editor').hidden=false;
    };
    $('summary').onclick = () => setTimeout(() => {
      const pre = document.createElement('pre');
      pre.textContent=JSON.stringify(window.wrong ? {} : cur.expectedBody.input);
      $('#simulation-engine').appendChild(pre);
    },130);
    $('#dl').onclick = () => {
      const a = document.createElement('a');
      const report = {input:cur.expectedBody.input,result:window.data};
      a.download='simulation-311.json';
      a.href=URL.createObjectURL(new Blob([JSON.stringify(report)],{type:'application/json'}));
      a.click();
    };
  },250);
};
</script>"""


def exercise():
    with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
        out = Path(work)
        ext = batches.package(batches.OLD_HELPER, out / "queue", 2, True)
        fields = runner.checked_jobs(ext)
        gates = list(range(1, 10))
        data = dict(schema_version=5, engine_build="offline-test", runs=2, seeds=[311, 312],
                    report=dict(version=2, clock="simulation_elapsed", telemetry=dict(finish_seconds=[99.5]*18)),
                    finish_order=[list(range(9))]*2, gates=[gates]*2, moods=[[5]*9]*2,
                    skill_procs=[dict(activations=[], effects=[])]*2)
        browser = pw.chromium.launch(headless=True, executable_path=pw.chromium.executable_path)
        ctx = browser.new_context(accept_downloads=True, service_workers="block", offline=True)
        ctx.route("**/*", lambda route: route.fulfill(content_type="text/html", body=FIXTURE)
                  if route.request.url == runner.SITE else route.abort())
        page = ctx.new_page()
        page.on("pageerror", lambda error: print("Fixture error", error))
        page.goto(runner.SITE)
        runner.wait_for_setup(page, ext, 1)
        page.set_content('<aside aria-label="Service notifications"><strong>Browser verification</strong></aside>')
        try:
            runner.collect_one(page, ext, out, fields[0])
            raise AssertionError("Browser check ignored")
        except ValueError as error:
            assert "verification" in str(error)
        assert not list(out.glob("*.started"))
        page.goto(runner.SITE)
        page.evaluate("([j,d]) => {window.jobs=j;window.data=d;}", [fields[:3], data])
        for i, job in enumerate(fields[:2]):
            print(runner.collect_one(page, ext, out, job, compact=i == 1))
            assert runner.collect_one(page, ext, out, job) == 'already verified'
        assert (out / "simulation-gm-test.json").is_file()
        compact = out / ("simulation-" + fields[1]["id"] + ".json.gz")
        assert runner.check_export(compact, fields[1]) == "offline-test"
        assert page.evaluate("window.starts") == 2
        page.evaluate("window.wrong=true")
        for wanted in ('report input differs', 'may already have run'):
            try:
                runner.collect_one(page, ext, out, fields[2])
                raise AssertionError("Wrong report accepted")
            except ValueError as error:
                print(error)
                assert wanted in str(error)
        assert page.evaluate("window.starts") == 3
        assert len(list(out.glob('simulation*.json'))) == 1
        assert len(list(out.glob('simulation*.json.gz'))) == 1
        compact.write_bytes(compact.read_bytes()[:-10])
        try:
            runner.collect_one(page, ext, out, fields[1], compact=True)
            raise AssertionError("Truncated compact export accepted")
        except ValueError as error:
            assert 'compressed' in str(error)
        assert page.evaluate("window.starts") == 3
        assert not list(out.glob("*.partial"))
        ctx.close()
        browser.close()
        print("Passed offline Chromium checks")


if __name__ == '__main__':
    exercise()
