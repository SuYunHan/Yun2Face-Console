"""Run the account-switching UI code with a fake DOM and deferred API responses."""
from pathlib import Path
import shutil
import subprocess

import pytest


APP_JS = Path(__file__).resolve().parents[1] / "web" / "app.js"
HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const between = (start, end) => source.slice(source.indexOf(start), source.indexOf(end));
class Element {
  constructor(tag = '') {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.value = '';
    this.textContent = '';
    this.innerHTML = '';
    this.disabled = false;
  }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.append(node); }
  replaceChildren() { this.children = []; this.innerHTML = ''; }
  getAttribute() { return null; }
  inputs() { return this.tag === 'input' ? [this] : this.children.flatMap(child => child.inputs()); }
}
const elements = Object.create(null);
const $ = id => elements[id] ??= new Element();
const requests = [];
const context = vm.createContext({
  assert, $, requests, setSelectedScheduleDays: () => {},
  MAP_SYSTEM: {config: {provider: 'amap', map_type: 'normal', amap_key: 'old'}},
  localStorage: {saved: null, setItem(k, v) { this.saved = v; }},
  renderConfigHint() {}, previewCmd() {}, renderDetectOptions() {}, escHtml: x => x,
  R: { projects: [], photos: [], projectRevision: 0, folderRevision: 0, loadRevision: 0 },
  S: {student: 'A', revision: 0}, SCH: {revision: 0}, log: () => {}, loadStudents: async () => {}, loadImages: async () => {},
  document: {createElement: tag => new Element(tag), querySelectorAll: () => $('configForm').inputs()},
  api: (url, body) => new Promise((resolve, reject) => requests.push({url, body, resolve, reject})),
});
const tested = between('async function selectStudent(', '/* ---------------------------------------------------------------- 列表 */')
  + between('let statisticsRevision', 'function setResult(')
  + between('function readUpload(', 'async function newStudent(')
  + between('async function loadSchedulePhotos(', 'function renderScheduleOrphans(')
  + between('async function onProjectChange()', 'function projectConfigPath()')
  + between('function onMapTypeChanged(', 'const ROUTE =')
  + between('async function saveMapConfig()', 'async function testCurrentMapProvider()')
  + between('const CONTROL_CONFIG', 'function escHtml');
const watchdog = setTimeout(() => { console.error('unsettled UI test'); process.exitCode = 1; }, 2000);
vm.runInContext(tested + process.argv[2], context)
  .catch(error => { console.error(error); process.exitCode = 1; })
  .finally(() => clearTimeout(watchdog));
"""


def _run_js(scenario):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the front-end behavioral regressions")
    result = subprocess.run([node, "-e", HARNESS, str(APP_JS), f"(async () => {{ {scenario} }})()"],
                            capture_output=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr


def test_config_save_uses_the_account_that_provided_the_form():
    _run_js(r"""
        const a = loadControlConfig();
        assert.equal($('configSave').disabled, true);
        requests[0].resolve({config: {Yun: {school_name: 'A form'}}});
        await a;
        assert.equal($('configSave').disabled, false);
        const saveA = saveControlConfig();
        assert.equal(requests[1].body.student, 'A');
        assert.equal(requests[1].body.config.Yun.school_name, 'A form');
        assert.equal($('configSave').disabled, true);

        await selectStudent('B', false);
        assert.equal($('configForm').inputs().length, 0);
        await saveControlConfig();
        assert.equal(requests.length, 2);
        const readB = loadControlConfig();
        requests[1].resolve({ok: true});
        await saveA;
        assert.equal($('configSave').disabled, true);
        assert.match($('configStatus').textContent, /正在读取/);
        requests[2].resolve({config: {Yun: {school_name: 'B form'}}});
        await readB;
        const saveB = saveControlConfig();
        assert.equal(requests[3].body.student, 'B');
        assert.equal(requests[3].body.config.Yun.school_name, 'B form');
        requests[3].resolve({ok: true});
        await saveB;

        const staleB = loadControlConfig();
        await selectStudent('A', false);
        const currentA = loadControlConfig();
        requests[5].resolve({config: {Yun: {school_name: 'fresh A'}}});
        await currentA;
        requests[4].resolve({config: {Yun: {school_name: 'stale B'}}});
        await staleB;
        assert.equal($('configForm').inputs()[0].value, 'fresh A');
        assert.match($('configStatus').textContent, /已读取 A/);
    """)


def test_statistics_ignore_stale_successes_and_errors():
    _run_js(r"""
        const a = loadStatistics();
        await selectStudent('B', false);
        assert.equal($('statsSemester').textContent, '—');
        const firstB = loadStatistics();
        const lastB = loadStatistics();
        requests[2].resolve({semester: 'fresh B', total: 21});
        await lastB;
        requests[1].reject(new Error('older B request failed'));
        await firstB;
        requests[0].resolve({semester: 'stale A', total: 57});
        await a;
        assert.equal($('statsStudent').textContent, 'B');
        assert.equal($('statsSemester').textContent, 'fresh B');
        assert.match($('statsMessage').textContent, /数据来源：B/);
        assert.match($('statsGrid').innerHTML, /<strong>21<\/strong>/);
        assert.doesNotMatch($('statsGrid').innerHTML, /<strong>57<\/strong>/);
    """)


def test_pending_upload_and_schedule_photos_are_discarded_on_switch():
    _run_js(r"""
        let finish;
        globalThis.FileReader = class {
          readAsDataURL() { finish = () => this.onload(); }
        };
        const pending = uploadPicked({files: [{name: 'a.png'}, {name: 'b.png'}]});
        const schedule = loadSchedulePhotos();
        await selectStudent('B', false);
        finish();
        requests[0].resolve({images:[{name:'a.png', stem:'a'}]});
        await Promise.all([pending, schedule]);
        assert.equal(requests.length, 1, 'no upload to B');
        assert.equal(SCH.photos.length, 0);
        assert.equal($('schSave').disabled, true);
    """)


def test_history_reset_and_late_preview_cannot_save_under_other_account():
    _run_js(r"""
        HISTORY.terms = [{value:'term'}];
        HISTORY.runs = [{id:'one'}];
        HISTORY.owner = 'A';
        HISTORY.record = {data:{pointsList:[{}]}};
        const history = previewHistory(0);
        await selectStudent('B', false);
        requests[0].resolve({data:{pointsList:[{}]}});
        await history;
        assert.equal($('historySave').disabled, true);
        assert.equal(HISTORY.record, null);
        assert.equal(HISTORY.runs.length, 0);
        await saveHistoryPreview();
        assert.equal(requests.length, 1);
    """)


def test_password_is_hidden_cleared_after_save_and_preserved_when_blank():
    _run_js(r"""
        const load = loadControlConfig();
        requests[0].resolve({config: {Login: {password: '__MASKED__'}}});
        await load;
        const input = $('configForm').inputs()[0];
        assert.equal(input.type, 'password');
        input.value = 'fixture-secret';
        const save = saveControlConfig();
        assert.equal(requests[1].body.config.Login.password, 'fixture-secret');
        requests[1].resolve({ok: true});
        await save;
        assert.equal(input.value, '');
        const again = saveControlConfig();
        assert.equal(requests[2].body.config.Login.password, '__KEEP__');
        requests[2].resolve({ok: true});
        await again;
    """)


def test_config_edits_send_the_last_acknowledged_version():
    _run_js(r"""
        const read = loadControlConfig();
        requests[0].resolve({config: {User: {device_name: 'fixture'}}, version: 'one'});
        await read;
        const first = saveControlConfig();
        assert.equal(requests[1].body.version, 'one');
        requests[1].resolve({ok: true, version: 'two'});
        await first;
        const second = saveControlConfig();
        assert.equal(requests[2].body.version, 'two');
        requests[2].reject(new Error('配置已变更'));
        await second;
        assert.match($('configStatus').textContent, /配置已变更/);
    """)


def test_run_switch_drops_stale_photos_and_task_lists():
    _run_js(r"""
        R.projects = ['A','B'].map(student => ({student, path: student,
                      task_dirs: [{name: 'tasks_' + student, files: 1}]}));
        $('rProject').value = '0';
        const a = onProjectChange();
        $('rMode').value = 'real';
        $('rSaveToken').checked = true;
        $('rPhoto').value = '0';
        $('rProject').value = '1';
        const b = onProjectChange();
        assert.equal($('rMode').value, 'dry');
        assert.equal($('rSaveToken').checked, false);
        assert.equal($('rPhoto').value, '');
        for (const account of ['B','A']) {
          const rows = requests.filter(r => r.url.includes('=' + account));
          assert.equal(rows.length, 2);
          for (const r of rows) r.resolve({images: [{name: account + '.jpg', stem: account,
            annotation: {state: 'ok'}}], tasks: [{file: account + '.json'}]});
          await (account === 'B' ? b : a);
        }
        assert.equal(R.project.student, 'B');
        assert.equal(R.photos.length, 1);
        assert.equal(R.photos[0].student, 'B');
        assert.match($('rTask').innerHTML, /B.json/);
        assert.doesNotMatch($('rTask').innerHTML, /A.json/);
        const changing = onFolderChange();
        assert.equal($('rTask').disabled, true);
        requests.at(-1).reject(new Error('simulated'));
        await changing;
        assert.equal($('rTask').disabled, true);
        assert.doesNotMatch($('rTask').innerHTML, /B.json/);
    """)


def test_failed_map_save_never_publishes_pending_keys():
    _run_js(r"""
        $('cfg_amap_key').value = 'new-demo';
        const save = saveMapConfig();
        requests[0].reject(new Error('disk'));
        await save;
        assert.equal(localStorage.saved, null);
        assert.equal(MAP_SYSTEM.config.amap_key, 'old');
        const ok = saveMapConfig();
        requests[1].resolve({ok:true, config: requests[1].body.config});
        await ok;
        assert.equal(MAP_SYSTEM.config.amap_key, 'new-demo');
        assert.doesNotMatch(localStorage.saved || '', /new-demo/);
    """)
