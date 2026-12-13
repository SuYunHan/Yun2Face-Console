/* Yun2Face 控制台前端（原生 JS，无构建步骤） */
'use strict';

const S = {
  students: [],
  student: null,
  images: [],
  cfg: null,
  edit: null,        // {name, stem, ann, size}
};

const $ = (id) => document.getElementById(id);
const API_BASE_URL = (window.YUN_API_BASE_URL || '').replace(/\/+$/, '');
const TABS = ['face', 'stats', 'history', 'task', 'run', 'schedule', 'route', 'nodes', 'mapcfg', 'config'];

/* 后端时间戳是 Unix 秒，这里统一格式化为本地 YYYY-MM-DD HH:MM:SS。 */
function fmtTs(ts) {
  if (ts === null || ts === undefined || ts === '') return '—';
  const d = new Date(Number(ts) * 1000);
  if (isNaN(d.getTime())) return '—';
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} `
       + `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/* 按指定时区偏移（分钟，东八区=480）格式化。
   定时任务固定按后端声明的时区解释/显示，避免服务器是 UTC 时“下次”看起来差 8 小时。 */
function fmtTsIn(ts, offsetMin) {
  if (ts === null || ts === undefined || ts === '') return '—';
  const d = new Date(Number(ts) * 1000 + (Number(offsetMin) || 0) * 60000);
  if (isNaN(d.getTime())) return '—';
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} `
       + `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

function log(msg, cls) {
  const el = $('log');
  const t = new Date().toLocaleTimeString();
  el.textContent += `[${t}] ${msg}\n`;
  el.scrollTop = el.scrollHeight;
}

async function api(path, body) {
  const opt = body
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
    : {};
  const r = await fetch(`${API_BASE_URL}${path}`, opt);
  const j = await r.json().catch(() => ({ ok: false, error: `API 响应不是 JSON（HTTP ${r.status}）` }));
  if (!r.ok || (!j.ok && j.error)) throw new Error(j.error || 'HTTP ' + r.status);
  return j;
}

async function photoDataUrl(kind, student, name) {
  const { mime_type, data } = await api(`/api/media/${kind}/${encodeURIComponent(student)}/${encodeURIComponent(name)}`);
  return `data:${mime_type};base64,${data}`;
}

/* ---------------------------------------------------------------- 浅色 / 深色主题管理 */
function getResolvedTheme() {
  const meta = document.querySelector('meta[name="color-scheme"]');
  const stored = localStorage.getItem('color-scheme');
  if (stored === 'light' || stored === 'dark') return stored;
  if (meta && (meta.content === 'light' || meta.content === 'dark')) return meta.content;
  const isDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  return isDark ? 'dark' : 'light';
}

function updateThemeUI() {
  const resolved = getResolvedTheme();
  const textEl = $('themeText');
  if (textEl) {
    // 提示切换至另一模式
    textEl.textContent = resolved === 'dark' ? '浅色模式' : '深色模式';
  }
  const btn = $('themeToggle');
  if (btn) {
    const tip = resolved === 'dark' ? '切换至浅色模式' : '切换至深色模式';
    btn.setAttribute('title', tip);
    btn.setAttribute('aria-label', tip);
  }
}

function toggleTheme() {
  const isDarkOS = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  const current = getResolvedTheme();
  const target = current === 'dark' ? 'light' : 'dark';
  const systemScheme = isDarkOS ? 'dark' : 'light';
  const meta = document.querySelector('meta[name="color-scheme"]');

  if (target === systemScheme) {
    // 恢复跟随系统偏好，避免不可见地钉住主题
    localStorage.removeItem('color-scheme');
    if (meta) meta.content = 'light dark';
    document.documentElement.removeAttribute('data-theme');
  } else {
    // 显式锁定用户偏好
    localStorage.setItem('color-scheme', target);
    if (meta) meta.content = target;
    document.documentElement.setAttribute('data-theme', target);
  }
  updateThemeUI();
}

function initTheme() {
  try {
    const saved = localStorage.getItem('color-scheme');
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (saved === 'light' || saved === 'dark') {
      if (meta) meta.content = saved;
      document.documentElement.setAttribute('data-theme', saved);
    }
  } catch (e) {}

  if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
      updateThemeUI();
    });
  }
  window.addEventListener('storage', (e) => {
    if (e.key === 'color-scheme') {
      const meta = document.querySelector('meta[name="color-scheme"]');
      if (e.newValue === 'light' || e.newValue === 'dark') {
        if (meta) meta.content = e.newValue;
        document.documentElement.setAttribute('data-theme', e.newValue);
      } else {
        if (meta) meta.content = 'light dark';
        document.documentElement.removeAttribute('data-theme');
      }
      updateThemeUI();
    }
  });
  updateThemeUI();
}

/* ---------------------------------------------------------------- 初始化 */
async function boot() {
  initTheme();
  activateTab(tabFromUrl());
  const mapConfig = loadMapConfig();
  try {
    S.cfg = await api('/api/config');
    $('paths').textContent = `照片：${S.cfg.photos}　|　标注：${S.cfg.annos}`;
    const d = S.cfg.detect_available;
    $('detect').textContent = d[0] ? '自动检测：可用' : '自动检测：不可用';
    $('detect').className = 'badge ' + (d[0] ? 'b-ok' : 'b-warn');
    if (!d[0]) log('自动检测不可用：' + d[1], 'warn');
    await loadStudents();
    log(`就绪：${S.students.length} 个学号目录，共 `
        + `${S.students.reduce((a, s) => a + s.photos, 0)} 张照片、`
        + `${S.students.reduce((a, s) => a + s.annos, 0)} 份标注。`
        + '选择学号查看照片，打开「跑步任务」查看任务表。');

    const stu = new URLSearchParams(location.search).get('student');
    if (stu && S.students.some(x => x.student === stu)) {
      await selectStudent(stu, false);
    }
    await mapConfig;
    const q = new URLSearchParams(location.search);
    const tab = tabFromUrl();
    if (tab !== 'mapcfg') await switchTab(tab, false);
    if (tabFromUrl() === 'task' && q.get('open_task')) await openTask(q.get('open_task'));
    if (tab === 'face' && S.student === stu && stu && q.get('open')) await openEdit(q.get('open'));
  } catch (e) {
    log('初始化失败：' + e.message);
  }
}

async function loadStudents() {
  const j = await api('/api/students');
  S.students = j.students;
  const countEl = $('stuCount');
  if (countEl) countEl.textContent = S.students.length;
  $('accountLabel').textContent = S.student || '选择学号';
  const box = $('stus');
  box.innerHTML = '';
  if (!S.students.length) box.innerHTML = '<div class="hint" style="padding:10px;text-align:center">还没有任何学号目录</div>';
  for (const s of S.students) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'stu' + (s.student === S.student ? ' active' : '');
    button.setAttribute('aria-pressed', String(s.student === S.student));
    button.innerHTML = `<span>${s.student}</span><small>${s.photos}/${s.annos}</small>`;
    button.onclick = () => selectStudent(s.student);
    box.appendChild(button);
  }
  filterStudents($('stuSearch').value);
}

function toggleAccountPanel() {
  const button = $('accountToggle');
  button.setAttribute('aria-expanded', String(button.getAttribute('aria-expanded') !== 'true'));
}

function filterStudents(keyword) {
  const kw = (keyword || '').trim().toLowerCase();
  const items = document.querySelectorAll('#stus .stu');
  items.forEach(el => {
    const text = el.querySelector('span')?.textContent.toLowerCase() || '';
    el.style.display = text.includes(kw) ? 'flex' : 'none';
  });
}

async function selectStudent(name, refreshTab = true) {
  if (name !== S.student) {
    resetControlConfig();
    resetStatistics(name);
    S.revision = (S.revision || 0) + 1;
    S.images = [];
    $('rows').innerHTML = '';
    if ($('edit').open) closeEdit();
    S.edit = null;
    resetHistory(name);
    SCH.revision++;
    SCH.editing = null;
    SCH.items = [];
    SCH.photos = [];
    for (const id of ['scheduleList', 'schPhoto', 'schDetect', 'schTask', 'schOrphans']) $(id).innerHTML = '';
    $('schName').value = '';
    $('schMode').value = 'dry';
    $('schSaveToken').checked = false;
    $('schTimeStart').value = '07:00';
    $('schTimeEnd').value = '08:00';
    setSelectedScheduleDays([1, 2, 3, 4, 5, 6, 7]);
    $('schSave').disabled = true;
  }
  const revision = S.revision;
  S.student = name;
  $('title').textContent = name;
  $('accountLabel').textContent = name;
  const toggle = $('accountToggle');
  if (toggle.getAttribute('aria-expanded') === 'true') {
    toggle.setAttribute('aria-expanded', 'false');
    if (toggle.offsetWidth) toggle.focus({ preventScroll: true });
  }
  await loadStudents();
  if (revision !== S.revision) return;
  await loadImages();
  if (!refreshTab || revision !== S.revision) return;
  if (!$('pane-config').hidden) await loadControlConfig();
  if (!$('pane-stats').hidden) await loadStatistics();
  if (!$('pane-history').hidden) await loadHistoryTerms();
  // 定时运行页跟随左栏学号：切换学号即切换该学号的定时任务列表（正在修改的项一并取消）
  if (!$('pane-schedule').hidden) { SCH.editing = null; await loadSchedules(); }
}

/* ---------------------------------------------------------------- 列表 */
const ANN_BADGE = {
  missing: ['b-dim', '无标注'],
  ok: ['b-ok', '已绑定'],
  stale_path: ['b-warn', '路径过期'],
  mismatch: ['b-bad', '内容不符'],
  unbound: ['b-bad', '缺哈希'],
  broken: ['b-bad', 'JSON 损坏'],
};

async function loadImages() {
  const student = S.student;
  if (!student) return;
  const j = await api('/api/images?student=' + encodeURIComponent(student));
  if (student !== S.student) return;
  S.images = j.images;
  const tb = $('rows');
  tb.innerHTML = '';
  if (!S.images.length) {
    tb.innerHTML = '<tr role="row"><td role="cell" colspan="6" class="photo-empty hint" style="padding:18px">该目录下没有图片，可点“添加照片”</td></tr>';
    return;
  }
  for (const im of S.images) {
    const tr = document.createElement('tr');
    tr.setAttribute('role', 'row');
    const [cls, label] = ANN_BADGE[im.annotation.state] || ['b-dim', im.annotation.state];
    tr.innerHTML = `
      <td class="photo-thumb" role="cell"><img class="tn" alt="缩略图加载中" onclick="if (this.src) zoom(this.src)"></td>
      <td role="cell"><div>${im.name}</div>
          <div class="mono" style="color:#9aa3b5">${im.sha256 ? im.sha256.slice(0, 16) + '…' : '（无法读取）'}</div>
          ${im.error ? `<div class="detail" style="color:#ff5c5c">${im.error}</div>` : ''}</td>
      <td role="cell">${im.size ? im.size[0] + '×' + im.size[1] : '—'}<br><span class="hint">${(im.bytes / 1024 / 1024).toFixed(2)} MB</span></td>
      <td class="photo-status" role="cell" data-label="标注状态"><span class="badge ${cls}">${label}</span>
          ${im.annotation.detail ? `<div class="detail">${im.annotation.detail}</div>` : ''}</td>
      <td class="photo-check" role="cell" data-label="质量预检" id="res-${im.stem}"><span class="hint">未检查</span></td>
      <td class="ops" role="cell">
        <button onclick="check('${im.name}')">预检</button>
        <button onclick="openEdit('${im.name}')">标注</button>
        <button onclick="autodetect('${im.name}')">重检测</button>
        <button onclick="preview('${im.name}')">参考线</button>
        <button class="danger" onclick="delPhoto('${im.name}')">删除</button>
      </td>`;
    tb.appendChild(tr);
    const thumbnail = tr.querySelector('.tn');
    photoDataUrl('thumb', student, im.name).then(src => {
      thumbnail.alt = im.name;
      thumbnail.src = src;
    }).catch(() => { thumbnail.alt = '缩略图加载失败'; });
  }
  log(`已加载 ${S.student}：${S.images.length} 张`);
}

let statisticsRevision = 0;

function resetStatistics(student) {
  statisticsRevision++;
  $('statsStudent').textContent = student || '请选择学号';
  $('statsSemester').textContent = '—';
  $('statsMessage').textContent = student ? '正在读取当前学期记录…' : '选择学号后点击“刷新统计”。';
  $('statsGrid').replaceChildren();
  const foot = $('statsFootnote');
  if (foot) foot.textContent = '';
}

async function loadStatistics() {
  const student = S.student;
  resetStatistics(student);
  if (!student) return;
  const revision = statisticsRevision;
  const isCurrent = () => revision === statisticsRevision && student === S.student;
  const message = $('statsMessage');
  const grid = $('statsGrid');
  const foot = $('statsFootnote');
  try {
    const d = await api('/api/statistics?student=' + encodeURIComponent(student));
    if (!isCurrent()) return;
    $('statsSemester').textContent = d.semester || '当前学期';
    message.textContent = `数据来源：${student} · 服务端历史记录`;
    const effective = d.effective ?? ((d.morning_effective ?? 0) + (d.evening_effective ?? 0));
    grid.innerHTML = [
      ['本学期共跑', d.total],
      ['有效总次数', effective],
      ['合格次数', d.qualified],
      ['不合格次数', d.unqualified],
      ['早晨跑步', d.morning],
      ['早晨有效次数', d.morning_effective ?? 0],
      ['晚上跑步', d.evening],
      ['晚上有效次数', d.evening_effective ?? 0],
    ].map(([label, value]) => `<div class="stat-card"><b>${label}</b><strong>${value}</strong></div>`).join('');
    if (foot) {
      foot.textContent = '说明：有效次数按服务端计入有效标记（effectiveNum=1）统计，与 App 首页有效进度一致；同日超次等记录可能显示合格但不计入有效次数。';
    }
  } catch (e) {
    if (!isCurrent()) return;
    message.textContent = e.message;
    grid.innerHTML = '<div class="badge b-bad">统计读取失败</div>';
  }
}

const HISTORY = { terms: [], runs: [], record: null, owner: null, revision: 0 };

function clearHistoryPreview() {
  HISTORY.record = null;
  HISTORY.owner = null;
  $('historySave').disabled = true;
  $('historyPreviewTitle').textContent = '预览';
  $('historyJson').textContent = '选择一条记录后查看 JSON 预览。';
  $('historyMap').hidden = true;
  $('historyCanvas').hidden = true;
  return ++HISTORY.revision;
}

function resetHistory(student) {
  HISTORY.terms = [];
  HISTORY.runs = [];
  $('historyTerm').innerHTML = '';
  $('historyRuns').innerHTML = '';
  $('historyStudent').textContent = student || '请选择学号';
  $('historyMessage').textContent = '';
  return clearHistoryPreview();
}
async function loadHistoryTerms() {
  const revision = resetHistory(S.student);
  if (!S.student) { $('historyStudent').textContent = '请选择学号'; return; }
  $('historyStudent').textContent = S.student;
  $('historyMessage').textContent = '正在读取学期…';
  try {
    const j = await api('/api/history/terms?student=' + encodeURIComponent(S.student));
    if (revision !== HISTORY.revision) return;
    HISTORY.terms = j.terms || [];
    $('historyTerm').innerHTML = HISTORY.terms.map((t, i) => `<option value="${i}">${t.key || t.sjd}</option>`).join('');
    $('historyMessage').textContent = `${HISTORY.terms.length} 个学期`;
    await loadHistoryRuns();
  } catch (e) { if (revision === HISTORY.revision) $('historyMessage').textContent = e.message; }
}
async function loadHistoryRuns() {
  const revision = clearHistoryPreview();
  HISTORY.runs = [];
  $('historyRuns').innerHTML = '';
  const term = HISTORY.terms[Number($('historyTerm').value)];
  if (!term) return;
  try {
    const j = await api(`/api/history/runs?student=${encodeURIComponent(S.student)}&table=${encodeURIComponent(term.value || '')}`);
    if (revision !== HISTORY.revision) return;
    HISTORY.runs = j.runs || [];
    $('historyRuns').innerHTML = HISTORY.runs.length ? `<table><thead><tr><th>时间</th><th>里程</th><th>状态</th><th>操作</th></tr></thead><tbody>` +
      HISTORY.runs.map((r, i) => `<tr><td>${r.recordEndTime || r.endTime || '—'}</td><td>${r.recordMileage ?? '—'} km</td><td>${r.isQualified === '1' ? '合格' : '不合格'}</td><td><button onclick="previewHistory(${i})">预览</button></td></tr>`).join('') + '</tbody></table>' : '<div class="hint">该学期没有历史记录。</div>';
  } catch (e) { if (revision === HISTORY.revision) $('historyRuns').innerHTML = `<span class="badge b-bad">${e.message}</span>`; }
}
async function previewHistory(index) {
  const revision = clearHistoryPreview();
  const student = S.student;
  const term = HISTORY.terms[Number($('historyTerm').value)], row = HISTORY.runs[index];
  try {
    const j = await api(`/api/history/detail?student=${encodeURIComponent(S.student)}&table=${encodeURIComponent(term.value || '')}&id=${encodeURIComponent(row.id)}`);
    if (revision !== HISTORY.revision || student !== S.student) return;
    HISTORY.record = j;
    HISTORY.owner = student;
    const data = j.data || {}, points = data.pointsList || [];
    $('historyPreviewTitle').textContent = `${data.recordEndTime || row.recordEndTime || ''} · ${data.recordMileage || row.recordMileage || '—'} km`;
    $('historyJson').textContent = JSON.stringify({ ...data, pointsList: points.slice(0, 8), _points: points.length }, null, 2);
    $('historySave').disabled = !points.length;
    try { await drawAmapHistory(points); }
    catch (mapError) {
      if (revision !== HISTORY.revision) return;
      showHistoryCanvas(points);
      $('historyPreviewTitle').textContent += ` · 离线地图（${mapError.message}）`;
    }
  } catch (e) {
    if (revision !== HISTORY.revision) return;
    $('historyJson').textContent = e.message;
    $('historySave').disabled = true;
  }
}
async function saveHistoryPreview() {
  if (!HISTORY.record || HISTORY.owner !== S.student || $('historySave').disabled) return;
  try { const r = await api('/api/history/save', { student: HISTORY.owner, record: HISTORY.record }); log('已保存历史记录：' + r.filename); alert('保存成功：' + r.path); }
  catch (e) { alert('保存失败：' + e.message); }
}

function setResult(stem, html, cls) {
  const el = $('res-' + stem);
  if (el) el.innerHTML = `<span class="badge ${cls}">${html}</span>`;
}

/* ---------------------------------------------------------------- 单张动作 */
async function check(name, silent) {
  const stem = name.replace(/\.[^.]+$/, '');
  if (!silent) setResult(stem, '检查中…', 'b-dim');
  try {
    const r = await api('/api/check', { student: S.student, name });
    if (r.ok) {
      setResult(stem, `通过 ${r.upload_bytes}B`, 'b-ok');
      if (!silent) log(`✅ ${name} 通过（上传 ${r.upload_bytes} B / ${r.upload_size.join('×')}）`);
    } else {
      const reason = (r.errors && r.errors[0]) || '未知原因';
      setResult(stem, '不通过', 'b-bad');
      if (!silent) log(`❌ ${name} 不通过：${reason}`);
    }
    return r;
  } catch (e) {
    setResult(stem, '出错', 'b-bad');
    if (!silent) log(`⚠ ${name} 检查出错：${e.message}`);
    return { ok: false, errors: [e.message] };
  }
}

async function autodetect(name, silent) {
  const stem = name.replace(/\.[^.]+$/, '');
  try {
    const r = await api('/api/autodetect', { student: S.student, name, save: true });
    if (r.ok) {
      log(`🔍 ${name} 已重新检测并写入标注`);
      await loadImages();
      await check(name, true);
    } else {
      log(`⚠ ${name} 检测失败：${(r.errors || []).join('；')}`);
      setResult(stem, '未检出', 'b-warn');
    }
  } catch (e) { log(`⚠ ${name} 检测出错：${e.message}`); }
}

async function preview(name) {
  const w = window.open('', '_blank');
  if (!w) { log('无法打开预览窗口'); return; }
  const body = w.document.body;
  body.textContent = '生成中…';
  try {
    const image = w.document.createElement('img');
    image.src = await photoDataUrl('preview', S.student, name);
    image.alt = name;
    image.style.maxWidth = '100%';
    image.style.maxHeight = 'calc(100vh - 16px)';
    body.replaceChildren(image);
  } catch (e) { w.close(); log('预览失败：' + e.message); }
}

async function delPhoto(name) {
  if (!confirm(`删除照片 ${name} 及其标注？此操作不可撤销。`)) return;
  const r = await api('/api/photo', { action: 'delete', student: S.student, name });
  log(`🗑 已删除 ${name}${r.annotation_removed ? '（含标注）' : ''}`);
  await loadImages();
}

async function batch(kind) {
  if (!S.student) return;
  const names = S.images.map(i => i.name);
  if (!names.length) return;
  const what = kind === 'autodetect' ? '重新检测并覆盖这 ' + names.length + ' 张的标注'
                                     : '预检这 ' + names.length + ' 张';
  if (!confirm(`确定${what}？`)) return;
  log(`▶ 批量${kind === 'autodetect' ? '生成标注' : '预检'}：${names.length} 张…`);
  const r = await api('/api/batch', {
    kind, student: S.student, images: names.map(n => ({ name: n })),
  });
  let ok = 0;
  for (const it of r.results) {
    const stem = it.name.replace(/\.[^.]+$/, '');
    if (it.ok) { ok++; setResult(stem, kind === 'check' ? `通过 ${it.upload_bytes}B` : '已生成', 'b-ok'); }
    else setResult(stem, kind === 'check' ? '不通过' : '未检出', 'b-warn');
  }
  log(`✔ 批量完成：${ok}/${r.results.length} 成功`);
  if (kind === 'autodetect') await loadImages();
}

function readUpload(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(fr.result);
    fr.onerror = fr.onabort = () => reject(fr.error || new Error('文件读取中断'));
    fr.readAsDataURL(file);
  });
}

async function uploadPicked(input) {
  const { student, revision } = S;
  if (!student) { alert('请先选择学号'); return; }
  const files = [...input.files];
  input.value = '';
  for (const f of files) {
    if (revision !== S.revision) break;
    try {
      const data = await readUpload(f);
      if (revision !== S.revision) break;
      const body = { student, name: f.name, data, overwrite: false };
      try {
        await api('/api/upload', body);
      } catch (err) {
        if (revision !== S.revision) break;
        if (!/^已存在[:：]/.test(err.message)) throw err;
        if (!confirm(`${f.name} 已存在，覆盖？`)) continue;
        await api('/api/upload', { ...body, overwrite: true });
      }
      log(`⬆ ${student} 已添加 ${f.name}`);
    } catch (err) { log(`⚠ ${f.name} 未添加：${err.message}`); }
  }
  if (revision === S.revision) await loadImages();
  else log('账号已切换，已取消剩余照片上传');
}

async function newStudent() {
  const d = prompt('新学号 / 目录名（字母数字下划线中文）：');
  if (!d) return;
  try {
    await api('/api/students', { action: 'create', student: d });
    log('已创建目录 ' + d);
    await selectStudent(d);
  } catch (e) { alert(e.message); }
}

async function renameStudent() {
  if (!S.student) return;
  const { student, revision } = S;
  const d = prompt('新名称：', S.student);
  if (!d || d === S.student) return;
  try {
    await api('/api/students', { action: 'rename', student, new_student: d });
    log(`已改名 ${student} → ${d}`);
    R.projects = [];
    if (revision === S.revision) await selectStudent(d);
    else await loadStudents();
  } catch (e) { alert(e.message); }
}

async function deleteStudent() {
  const student = S.student;
  if (!student || !confirm(`删除 ${student} 的配置、照片和标注？不可撤销。`)) return;
  try {
    await api('/api/students', { action: 'delete', student });
    log('已删除目录 ' + student);
    R.projects = [];
    if (S.student !== student) return loadStudents();
    await selectStudent(null, false);
    $('title').textContent = $('accountLabel').textContent = '请选择学号';
  } catch (err) { alert(err.message); }
}

function zoom(src) {
  const im = document.createElement('img');
  im.src = src; im.className = 'zoom';
  im.onclick = () => im.remove();
  document.body.appendChild(im);
}

/* ---------------------------------------------------------------- 标注编辑器 */
async function openEdit(name) {
  const student = S.student;
  const stem = name.replace(/\.[^.]+$/, '');
  const annotationUrl = `/api/annotation?student=${encodeURIComponent(student)}&stem=${encodeURIComponent(stem)}`;
  const j = await api(annotationUrl);
  let ann = j.annotation, size = j.photo_size;
  if (!j.exists) {
    if (!confirm('该照片还没有标注，现在用自动检测生成一份？')) return;
    const r = await api('/api/autodetect', { student, name, save: true });
    if (!r.ok) { alert('自动检测失败：' + (r.errors || []).join('；')); return; }
    await loadImages();
    const j2 = await api(annotationUrl);
    ann = j2.annotation; size = j2.photo_size;
  }
  if (!ann || !ann.box) { alert('标注格式不支持（需要 box + points 的单标注格式）'); return; }
  if (!size) { alert('无法读取照片尺寸'); return; }

  const img = $('editImg');
  try {
    const src = await photoDataUrl('file', student, name);
    if (student !== S.student) return;
    img.src = src;
    await img.decode();
  } catch (e) { log('照片加载失败：' + e.message); return; }
  if (student !== S.student) return;
  S.edit = { student, name, stem, ann: JSON.parse(JSON.stringify(ann)), size };
  $('editTitle').textContent = `编辑标注 — ${name}`;
  $('editScore').value = ann.score != null ? ann.score : 1;
  $('editGate').innerHTML = '<span class="hint">点"重新计算门限"查看当前框是否达标</span>';
  $('edit').showModal();
  drawOverlay();
  reevaluate();
}

function closeEdit() { $('edit').close(); }

$('edit').addEventListener('close', () => {
  S.edit = null;
  $('editImg').removeAttribute('src');
});

function drawOverlay() {
  const e = S.edit; if (!e) return;
  const ov = $('ov');
  const img = $('editImg');
  const W = img.clientWidth, H = img.clientHeight;
  ov.style.width = W + 'px'; ov.style.height = H + 'px';
  // 用"显示尺寸 / 原图尺寸"换算，避免 CSS 缩放导致错位
  const kx = W / e.size[0], ky = H / e.size[1];
  $('editScale').textContent = `原图 ${e.size[0]}×${e.size[1]}　显示比例 ${(kx * 100).toFixed(1)}%`;
  const [x1, y1, x2, y2] = e.ann.box;
  const px = (v, k) => v * k;

  ov.innerHTML = '';
  for (const frac of [0.20, 0.80]) {
    const d = document.createElement('div');
    d.className = 'gline'; d.style.top = (H * frac) + 'px';
    ov.appendChild(d);
  }
  for (const frac of [0.10, 0.90]) {
    const d = document.createElement('div');
    d.className = 'gv'; d.style.left = (W * frac) + 'px';
    ov.appendChild(d);
  }
  const box = document.createElement('div');
  box.className = 'box';
  box.style.left = px(x1, kx) + 'px'; box.style.top = px(y1, ky) + 'px';
  box.style.width = px(x2 - x1, kx) + 'px'; box.style.height = px(y2 - y1, ky) + 'px';
  ov.appendChild(box);
  e.ann.points.forEach((p, i) => {
    const d = document.createElement('div');
    d.className = 'pt'; d.dataset.i = i;
    d.style.left = px(p[0], kx) + 'px'; d.style.top = px(p[1], ky) + 'px';
    ov.appendChild(d);
  });
  attachDrag(box, kx, ky, 'box');
  ov.querySelectorAll('.pt').forEach(el => attachDrag(el, kx, ky, Number(el.dataset.i)));
}

function attachDrag(el, kx, ky, what) {
  el.addEventListener('pointerdown', ev => {
    if (!ev.isPrimary || ev.button !== 0) return;
    ev.preventDefault(); ev.stopPropagation();
    el.setPointerCapture(ev.pointerId);
    const { clientX, clientY } = ev;
    const ann = S.edit.ann;
    const original = what === 'box' ? ann.box : ann.points[what];
    const move = (e2) => {
      const dx = (e2.clientX - clientX) / kx, dy = (e2.clientY - clientY) / ky;
      const position = original.map((value, i) => value + (i % 2 === 0 ? dx : dy));
      if (what === 'box') {
        ann.box = position;
      } else {
        ann.points[what] = position;
      }
      el.style.left = position[0] * kx + 'px';
      el.style.top = position[1] * ky + 'px';
    };
    const finish = () => {
      el.removeEventListener('pointermove', move);
      if (S.edit) reevaluate();
    };
    el.addEventListener('pointermove', move);
    el.addEventListener('lostpointercapture', finish, { once: true });
  });
}

function currentAnn() {
  const e = S.edit;
  const score = parseFloat($('editScore').value);
  const ann = e.ann;
  ann.score = isNaN(score) ? ann.score : score;
  ann.space = ann.space || 'image';
  return ann;
}

/* 本地复算门限（与后端 core/check_framing 同一组阈值；仅用于即时反馈） */
function gateOf(ann, W, H) {
  const [x1, y1, x2, y2] = ann.box;
  const [p0, p1, p2, p3, p4] = ann.points;
  const w = x2 - x1;
  const jd = (a, b) => (b === 0 ? (a === 0 ? NaN : Math.sign(a) * Infinity) : a / b);
  const yaw = Math.abs(jd(p2[0] - (p0[0] + p1[0]) / 2, p1[0] - p0[0]));
  const eyeMid = (p0[1] + p1[1]) / 2;
  const pitch = jd(p2[1] - eyeMid, (p3[1] + p4[1]) / 2 - eyeMid);
  const roll = Math.abs(Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180 / Math.PI);
  const ratio = w / W;
  const rows = [
    ['框宽占比', ratio.toFixed(3), '0.400 ~ 0.650', ratio >= 0.40 && ratio <= 0.65],
    ['框 top', (y1 / H).toFixed(3), '≥ 0.200', y1 / H >= 0.20],
    ['框 bottom', (y2 / H).toFixed(3), '≤ 0.800', y2 / H <= 0.80],
    ['框 left', (x1 / W).toFixed(3), '≥ 0.100', x1 / W >= 0.10],
    ['框 right', (x2 / W).toFixed(3), '≤ 0.900', x2 / W <= 0.90],
    ['偏航 yaw', yaw.toFixed(3), '≤ 0.150', yaw <= 0.15],
    ['俯仰 pitch', pitch.toFixed(3), '0.300 ~ 0.800', pitch >= 0.30 && pitch <= 0.80],
    ['翻滚 roll', roll.toFixed(2) + '°', '≤ 15°', roll <= 15],
    ['检测分数', Number(ann.score).toFixed(3), '≥ 0.600', Number(ann.score) >= 0.60],
    ['完整在图内', '', 'x1≥0 且 x2≤W 且 y1≥0 且 y2≤H',
      x1 >= 0 && y1 >= 0 && x2 <= W && y2 <= H],
  ];
  return { rows, ok: rows.every(r => r[3]) };
}

function reevaluate() {
  const e = S.edit; if (!e) return;
  const ann = currentAnn();
  const g = gateOf(ann, e.size[0], e.size[1]);
  $('editKv').innerHTML = Object.entries({
    '框 (原图像素)': ann.box.map(v => Math.round(v)).join(', '),
    '五点顺序': '左眼 / 右眼 / 鼻尖 / 左嘴角 / 右嘴角',
  }).map(([k, v]) => `<b>${k}</b><span class="mono">${v}</span>`).join('');
  $('editGate').innerHTML =
    `<div style="margin-bottom:6px" class="badge ${g.ok ? 'b-ok' : 'b-bad'}">` +
    `${g.ok ? '当前框通过取景门' : '当前框不通过'}</div>` +
    '<table>' + g.rows.map(([n, v, req, ok]) =>
      `<tr><td>${n}</td><td class="mono">${v}</td><td class="hint">${req}</td>` +
      `<td>${ok ? '✔' : '✘'}</td></tr>`).join('') + '</table>';
}

async function resetFromDetect() {
  if (!S.edit || !confirm('重新自动检测会覆盖当前编辑内容，继续？')) return;
  const r = await api('/api/autodetect', { student: S.student, name: S.edit.name, save: true });
  if (!r.ok) { alert('检测失败：' + (r.errors || []).join('；')); return; }
  S.edit.ann = r.annotation;
  $('editScore').value = r.annotation.score;
  drawOverlay(); reevaluate();
  log('已用自动检测结果替换当前标注（未保存，点"保存并预检"生效）');
}

async function dropSourcePath() {
  if (!S.edit) return;
  const r = await api('/api/annotation',
    { action: 'drop_source_path', student: S.student, stem: S.edit.stem });
  if (r.removed) { delete S.edit.ann.source_path; log('已删除过期路径字段：' + r.removed); }
  else log('该标注没有 source_path 字段');
}

async function saveAnnotation() {
  const e = S.edit; if (!e || e.student !== S.student) return;
  const ann = currentAnn();
  try {
    await api('/api/annotation',
      { action: 'save', student: e.student, name: e.name, stem: e.stem, annotation: ann });
    if (e !== S.edit) return;
    log('💾 已保存标注 ' + e.stem + '.json');
    await loadImages();
    if (e !== S.edit) return;
    const r = await check(e.name, true);
    if (e !== S.edit) return;
    if (r.ok) log(`✅ ${e.name} 保存后预检通过`);
    else log(`❌ ${e.name} 保存后预检不通过：${(r.errors || [])[0]}`);
    closeEdit();
    await loadImages();
  } catch (err) { alert('保存失败：' + err.message); }
}

window.addEventListener('resize', () => {
  if (S.edit && $('edit').open) drawOverlay();
});

/* ================================================================ 跑步任务 */
const T = { tasks: [], cur: null, split: 10 };

function tabFromUrl() {
  const q = new URLSearchParams(location.search);
  const tab = q.get('tab');
  return TABS.includes(tab) ? tab : 'face';
}

function activateTab(which) {
  if (which !== 'face' && $('edit').open) closeEdit();
  if (which !== 'task' && $('taskDlg').open) $('taskDlg').close();
  if (which !== 'nodes' && $('nodeDlg') && $('nodeDlg').open) $('nodeDlg').close();
  for (const k of TABS) {
    const active = k === which;
    const tab = $('tab-' + k);
    $('pane-' + k).hidden = !active;
    tab.classList.toggle('active', active);
    if (active) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  }
  revealActiveTab();
}

function revealActiveTab() {
  const tabs = $('pageTabs');
  const tab = tabs.querySelector('[aria-current="page"]');
  if (!tab) return;
  const viewport = tabs.getBoundingClientRect();
  const button = tab.getBoundingClientRect();
  if (button.left < viewport.left) {
    tabs.scrollLeft += button.left - viewport.left - 3;
  } else if (button.right > viewport.right) {
    tabs.scrollLeft += button.right - viewport.right + 3;
  }
}

new ResizeObserver(revealActiveTab).observe($('pageTabs'));

function switchTab(which, updateUrl = true) {
  if (updateUrl && which !== tabFromUrl()) {
    const url = new URL(location.href);
    url.searchParams.set('tab', which);
    url.searchParams.delete('open');
    url.searchParams.delete('open_task');
    history.pushState(null, '', url);
    document.querySelector('main').scrollTop = 0;
    window.scrollTo(0, 0);
  }
  activateTab(which);
  if (which === 'task') return loadTasks();
  if (which === 'stats') return loadStatistics();
  if (which === 'history') return loadHistoryTerms();
  if (which === 'run') return Promise.all([loadRunOptions(), loadRuns()]);
  if (which === 'schedule') return loadSchedules();
  if (which === 'route') return loadRouteMeta();
  if (which === 'nodes') return loadNodes();
  if (which === 'mapcfg') return loadMapConfig();
  if (which === 'config') return loadControlConfig();
}

window.addEventListener('popstate', () => switchTab(tabFromUrl(), false));

/* ================================================================ 运行控制 */
const R = { runs: [], cfg: null, cur: null, since: 0, timer: null,
            configs: [], projects: [], photos: [], loadRevision: 0, projectRevision: 0, folderRevision: 0,
            project: null, folder: '', taskFile: '',
            foldedDates: new Set(), timeZoneOffset: null };

async function loadRunOptions() {
  const revision = ++R.loadRevision;
  try {
    const [cfg, pj] = await Promise.all([api('/api/configs'), api('/api/projects')]);
    if (revision !== R.loadRevision) return;
    const previous = R.project?.student || S.student;
    R.cfg = cfg;
    R.configs = cfg.configs;
    R.projects = pj.projects;
    $('runPrj').textContent = `项目扫描：${pj.root}　共 ${R.projects.length} 个账号项目　python：${cfg.python}`;

    const ps = $('rProject');
    ps.innerHTML = R.projects.map((p, i) =>
      `<option value="${i}">${escHtml(p.student || p.name)}` +
      `${p.token ? '' : '（token 空）'}` +
      `${p.school ? ' · ' + escHtml(p.school) : ''}</option>`).join('');
    ps.value = String(Math.max(0, R.projects.findIndex(p => p.student === previous)));
    await onProjectChange();
  } catch (e) {
    if (revision !== R.loadRevision) return;
    R.projects = [];
    $('rProject').innerHTML = '';
    await onProjectChange();
    log('加载运行选项失败：' + e.message);
  }
}

/* 定时任务：列表 + 修改。
   学号固定取左侧学号栏的选中项：切换学号 → 表单/列表一起切换，列表只显示该学号的任务。
   SCH.editing 非空时，上方表单进入“修改”模式。 */
const SCH = { revision: 0, items: [], editing: null, tz: null, photos: [] };

/* 左栏选中学号对应的账号项目；schedules 的 options.project 由它生成。 */
function scheduleProject() {
  if (!S.student) return null;
  return R.projects.find(p => (p.student || '') === S.student) || null;
}

/* 表单顶部显示当前学号与账号项目状态；返回该学号的账号项目（可能为 null）。 */
function renderScheduleStudent() {
  const el = $('schStudent'), hint = $('schStudentHint'), list = $('schListStudent');
  if (list) list.textContent = S.student ? `　·　学号 ${S.student}` : '';
  const p = scheduleProject();
  if (!S.student) {
    el.textContent = '请选择学号';
    el.style.color = '#ffb020';
    hint.textContent = '选择学号后会显示该学号的定时任务。';
    hint.style.color = '#ffb020';
  } else if (!p) {
    el.textContent = S.student;
    el.style.color = '#ff8a8a';
    hint.textContent = `学号 ${S.student} 没有账号项目（缺 config.ini），无法创建定时任务。`;
    hint.style.color = '#ff8a8a';
  } else {
    el.textContent = S.student;
    el.style.color = '';
    hint.textContent = `账号项目：${p.path}`;
    hint.style.color = '';
  }
  return p;
}

/* 显示后端使用的定时时区；若服务器本地时区不同（例如 UTC），明确提示。 */
function renderScheduleTz() {
  const el = $('schTZ');
  if (!el) return;
  const tz = SCH.tz || {};
  const label = tz.label || 'UTC+08:00';
  if (tz.matches_server === false) {
    el.innerHTML = `定时按 <b>${label}</b> 解释；服务器本地时区是 <b>${tz.server_label || '?'}</b>`
      + '（已按定时时区计算，不用改服务器时间）';
    el.style.color = '#ffb020';
  } else {
    el.textContent = `定时按 ${label} 解释`;
    el.style.color = '';
  }
}

async function loadSchedules() {
  const revision = ++SCH.revision;
  $('schSave').disabled = true;
  try {
    if (!R.projects.length) await loadRunOptions();
    if (revision !== SCH.revision) return;
    renderScheduleStudent();
    await fillScheduleFolders();
    if (revision !== SCH.revision) return;
    await loadSchedulePhotos(revision);
    if (revision !== SCH.revision) return;
    renderScheduleDetectOptions();
    const j = await api('/api/schedules');
    if (revision !== SCH.revision) return;
    SCH.tz = j.time_zone || null;
    const all = j.schedules || [];
    SCH.items = S.student ? all.filter(s => (s.options || {}).student === S.student) : [];
    renderScheduleTz();
    renderScheduleList();
    renderScheduleOrphans(all);
    if (SCH.editing && !SCH.items.some(s => s.id === SCH.editing)) SCH.editing = null;
    if (SCH.editing) {
      const item = SCH.items.find(s => s.id === SCH.editing);
      if (item) await applyScheduleForm(item);
      else { SCH.editing = null; updateScheduleFormMode(); }
    } else {
      updateScheduleFormMode();
    }
    if (revision === SCH.revision) $('schSave').disabled = !scheduleProject();
  } catch (e) {
    if (revision !== SCH.revision) return;
    $('scheduleList').textContent = '读取定时任务失败：' + e.message;
    log($('scheduleList').textContent);
  }
}

/* 人脸素材只取当前学号的（每次进入/切换都重读，避免沿用「运行控制」页的旧缓存）。 */
async function loadSchedulePhotos(revision = SCH.revision) {
  SCH.photos = [];
  if (S.student) {
    try {
      const j = await api('/api/images?student=' + encodeURIComponent(S.student));
      if (revision !== SCH.revision) return;
      SCH.photos = (j.images || []).map(im => ({
        student: S.student, name: im.name, stem: im.stem,
        ann: (im.annotation || {}).state !== 'missing',
      }));
    } catch (e) { log('读取该学号人脸素材失败：' + e.message); }
  }
  if (revision !== SCH.revision) return;
  $('schPhoto').innerHTML = '<option value="">（不使用人脸）</option>' +
    SCH.photos.map((x, i) => `<option value="${i}">${x.name}${x.ann ? '' : ' · 无 JSON'}</option>`).join('');
}

/* 其它学号的定时任务不显示，但给出数量，避免改名/换机器后“看不见”被误以为数据丢了。 */
function renderScheduleOrphans(all) {
  const el = $('schOrphans');
  if (!el) return;
  if (!S.student) { el.textContent = ''; return; }
  const others = (all || []).filter(s => (s.options || {}).student !== S.student);
  if (!others.length) { el.textContent = ''; return; }
  const names = [...new Set(others.map(s => (s.options || {}).student || s.name))];
  el.innerHTML = `另有 ${others.length} 条定时任务属于其他学号（${names.join('、')}），`
    + '在左侧选中对应学号后可查看、修改。';
}

function setScheduleDaysQuick(type) {
  const cbs = document.querySelectorAll('input[name="schDay"]');
  cbs.forEach(cb => {
    const val = Number(cb.value);
    if (type === 'all') cb.checked = true;
    else if (type === 'work') cb.checked = (val >= 1 && val <= 5);
    else if (type === 'weekend') cb.checked = (val === 6 || val === 7);
  });
}

function getSelectedScheduleDays() {
  const cbs = document.querySelectorAll('input[name="schDay"]:checked');
  return Array.from(cbs).map(cb => Number(cb.value)).sort((a, b) => a - b);
}

function setSelectedScheduleDays(days) {
  const set = new Set(Array.isArray(days) ? days.map(Number) : [1, 2, 3, 4, 5, 6, 7]);
  const cbs = document.querySelectorAll('input[name="schDay"]');
  cbs.forEach(cb => {
    cb.checked = set.has(Number(cb.value));
  });
}

function formatDaysOfWeek(days) {
  const d = Array.isArray(days) ? days.map(Number).sort((a, b) => a - b) : [1, 2, 3, 4, 5, 6, 7];
  if (!d.length || d.length === 7) return '每天';
  if (d.length === 5 && d.every((v, i) => v === i + 1)) return '工作日(一至五)';
  if (d.length === 2 && d[0] === 6 && d[1] === 7) return '周末(六日)';
  const map = { 1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日' };
  return d.map(v => map[v] || `周${v}`).join('、');
}

function renderScheduleList() {
  const box = $('scheduleList');
  if (!S.student) {
    box.innerHTML = '<div class="hint">请先选择学号。</div>';
    return;
  }
  if (!SCH.items.length) {
    box.innerHTML = `<div class="hint">学号 ${S.student} 还没有定时任务。</div>`;
    return;
  }
  const off = (SCH.tz && SCH.tz.offset_minutes) || 0;
  box.innerHTML = SCH.items.map(s => {
    const o = s.options || {};
    const stu = o.student || S.student;
    const next = s.next_run ? fmtTsIn(s.next_run, off) : '—';
    const retry = s.enabled && s.retry_at ? ` · 重试 ${fmtTsIn(s.retry_at, off)}` : '';
    const last = s.last_run ? `${s.last_run}（${fmtTsIn(s.last_started, off)}）` : '—';
    // 服务停机/任务停用期间错过的运行会被跳过并顺延，这里明确显示，避免误以为没跑。
    const skipped = s.skipped_count ? ` · <span style="color:#ffb020">已跳过 ${s.skipped_count} 次过期运行${s.last_skipped ? '（最近 ' + fmtTsIn(s.last_skipped, off) + '）' : ''}</span>` : '';
    const label = s.name && s.name !== stu ? ` <span class="hint">${s.name}</span>` : '';
    const grp = o.task_group || (o.task_file === 'female' ? 'female' : (o.task_file === 'male' ? 'male' : ''));
    let grpLabel = '';
    if (grp === 'female') grpLabel = '女组（1.2~1.6km · 动态随机化）';
    else if (grp === 'male') grpLabel = '男组（>1.6km · 动态随机化）';
    else grpLabel = o.task_file || '随机';
    const lastPick = s.last_task_file ? ` · 最近运行：${s.last_task_file}` : '';
    const dayLabel = formatDaysOfWeek(s.days_of_week);
    const timeLabel = s.time_of_day ? (s.time_of_day.includes('-') ? `${s.time_of_day.replace('-', ' ~ ')}（随机范围）` : s.time_of_day) : '07:00 ~ 08:00（随机范围）';
    return `<div class="runitem ${s.id === SCH.editing ? 'active' : ''}">
      <span class="st ${s.enabled ? 'st-running' : 'st-stopped'}">${s.enabled ? '启用' : '停用'}</span>
      <div class="run-description"><div><b>${stu}</b>${label}</div>
        <div class="meta">${dayLabel} ${timeLabel} · 下次 ${next}${retry} · 上次 ${last}${skipped}</div>
        <div class="meta">${o.mode === 'dry' ? '离线演练' : '真实运行'} · ${o.task_folder || '?'}/${grpLabel}${lastPick}${o.face_photo ? ' · 人脸 ' + o.face_photo : ''}</div>
        ${s.last_error ? `<div class="detail" style="color:#ff8a8a">${escHtml(s.last_error)}</div>` : ''}</div>
      <div class="run-actions">
        <button onclick="editSchedule('${s.id}')">修改</button>
        <button onclick="toggleSchedule('${s.id}',${!s.enabled})">${s.enabled ? '停用' : '启用'}</button>
        <button onclick="runScheduleNow('${s.id}')">立即运行</button>
        <button class="danger" onclick="deleteSchedule('${s.id}')">删除</button>
      </div>
    </div>`;
  }).join('');
}

function updateScheduleFormMode() {
  const item = SCH.editing ? SCH.items.find(s => s.id === SCH.editing) : null;
  $('schFormTitle').textContent = item ? '修改定时任务' : '新建定时任务';
  $('schSave').textContent = item ? '保存修改' : '保存定时任务';
  $('schCancel').hidden = !item;
  $('schEditHint').textContent = item ? `正在修改 ${item.name}（${item.id}）` : '';
}

/* 把某条已保存任务的配置回填到表单（目录/表/人脸逐级异步加载后再选中）。 */
async function applyScheduleForm(item) {
  const revision = SCH.revision;
  const o = item.options || {};
  $('schName').value = (item.name && item.name !== (o.student || '')) ? item.name : '';
  const tod = String(item.time_of_day || '07:00-08:00').trim();
  const parts = tod.split(/[-~至到]/).map(x => x.trim());
  if (parts.length >= 2 && parts[0] && parts[1]) {
    $('schTimeStart').value = parts[0];
    $('schTimeEnd').value = parts[1];
  } else if (parts.length === 1 && parts[0]) {
    $('schTimeStart').value = parts[0];
    $('schTimeEnd').value = parts[0];
  } else {
    $('schTimeStart').value = '07:00';
    $('schTimeEnd').value = '08:00';
  }
  $('schMode').value = o.mode === 'real' ? 'real' : 'dry';
  $('schSaveToken').checked = o.save_token !== false;
  await fillScheduleFolders();
  if (revision !== SCH.revision) return;
  if (o.task_folder && [...$('schFolder').options].some(x => x.value === o.task_folder)) {
    $('schFolder').value = o.task_folder;
    await fillScheduleTasks();
    if (revision !== SCH.revision) return;
  }
  const targetGroup = o.task_group || o.task_file;
  $('schTask').value = ['male', 'female'].includes(targetGroup) ? targetGroup : '';
  const ph = SCH.photos.findIndex(x => x.name === o.face_photo);
  $('schPhoto').value = ph >= 0 ? String(ph) : '';
  if (o.face_photo && ph < 0) {
    log(`定时任务的人脸照片不在当前学号素材里：${o.face_photo}（保存会清空该任务的人脸设置）`, 'warn');
  }
  renderScheduleDetectOptions();
  if (ph >= 0 && o.face_stem) {
    const want = (o.face_student || S.student) + '/' + o.face_stem + '.json';
    if ([...$('schDetect').options].some(x => x.value === want)) $('schDetect').value = want;
  }
  setSelectedScheduleDays(item.days_of_week || [1, 2, 3, 4, 5, 6, 7]);
  updateScheduleFormMode();
}

async function editSchedule(id) {
  SCH.editing = id;
  await loadSchedules();
  const item = SCH.items.find(s => s.id === id);
  if (!item) return;
  log(`正在修改定时任务 ${item.name}（${item.id}）`);
  $('pane-schedule').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function cancelScheduleEdit() {
  SCH.editing = null;
  $('schSaveToken').checked = false;
  setSelectedScheduleDays([1, 2, 3, 4, 5, 6, 7]);
  updateScheduleFormMode();
  log('已取消修改定时任务');
  loadSchedules();
}

async function fillScheduleFolders() {
  const p = scheduleProject();
  const folders = p ? (p.task_dirs || []) : [];
  $('schFolder').innerHTML = folders.map(f => `<option value="${f.name}">${f.name}（${f.files} 个表）</option>`).join('');
  await fillScheduleTasks();
}
async function fillScheduleTasks() {
  const p = scheduleProject(), folder = $('schFolder').value;
  if (!p || !folder) { $('schTask').innerHTML = ''; return; }
  $('schTask').innerHTML = `
    <option value="" disabled selected>请选择已手动分组的任务表组别</option>
    <option value="male">男组（>1.6km · 步频60~280 · 配速3~13 · 随机化）</option>
    <option value="female">女组（1.2~1.6km · 步频60~280 · 配速3~13 · 随机化）</option>
  `;
}
function renderScheduleDetectOptions() {
  const i = $('schPhoto').value;
  if (i === '') { $('schDetect').innerHTML = '<option value="">—</option>'; return; }
  const p = SCH.photos[Number(i)];
  if (!p) { $('schDetect').innerHTML = '<option value="">—</option>'; return; }
  $('schDetect').innerHTML = `<option value="${p.student}/${p.stem}.json">${p.stem}.json${p.ann ? '' : '（不存在）'}</option>`;
}
async function saveSchedule() {
  if ($('schSave').disabled) return;
  const revision = SCH.revision;
  if (!S.student) { alert('请先选择学号'); return; }
  const p = scheduleProject();
  if (!p) { alert(`学号 ${S.student} 没有账号项目（缺 config.ini），无法创建定时任务`); return; }
  if (!$('schFolder').value) {
    alert('该学号没有可用任务表：请先在「跑步任务」页导入/选择任务表');
    return;
  }
  const selectedGroup = $('schTask').value;
  if (!selectedGroup) { alert('请选择任务表组别'); return; }
  const photo = $('schPhoto').value === '' ? null : SCH.photos[Number($('schPhoto').value)];
  const options = { mode: $('schMode').value, project: p.path, student: p.student || S.student,
    save_token: $('schSaveToken').checked, task_folder: $('schFolder').value, task_file: selectedGroup, task_group: selectedGroup,
    face_student: photo ? S.student : null, face_photo: photo ? photo.name : null,
    face_stem: photo ? photo.stem : null };
  const name = ($('schName').value || '').trim() || (p.student || S.student);
  const tStart = ($('schTimeStart').value || '').trim();
  const tEnd = ($('schTimeEnd').value || '').trim();
  if (!tStart || !tEnd) {
    alert('请设置每天运行时间范围的起始时间与结束时间');
    return;
  }
  const days_of_week = getSelectedScheduleDays();
  if (!days_of_week.length) {
    alert('请至少选择一个每周运行日');
    return;
  }
  const time_of_day = (tStart === tEnd) ? tStart : `${tStart}-${tEnd}`;
  $('schSave').disabled = true;
  try {
    if (SCH.editing) {
      await api('/api/schedules', { action: 'update', id: SCH.editing,
        name, time_of_day, days_of_week, options });
      if (revision !== SCH.revision) return;
      log('已保存定时任务修改：' + name);
      SCH.editing = null;
    } else {
      await api('/api/schedules', { action: 'create', name, time_of_day, days_of_week, options });
      if (revision !== SCH.revision) return;
      log('已保存定时任务');
      $('schName').value = '';   // 新建成功后清空名称，避免下一条沿用
      setSelectedScheduleDays([1, 2, 3, 4, 5, 6, 7]);
    }
    $('schSaveToken').checked = false;
    updateScheduleFormMode();
    await loadSchedules();
  } catch (e) {
    if (revision === SCH.revision) {
      $('schSave').disabled = false;
      alert('保存定时任务失败：' + e.message);
    }
  }
}

/* 旧入口保留，等价于 saveSchedule（新建/修改共用同一套表单） */
async function createSchedule() { return saveSchedule(); }

async function toggleSchedule(id, enabled) {
  try { await api('/api/schedules', { action: 'toggle', id, enabled }); } catch (e) { alert(e.message); }
  await loadSchedules();
}

async function deleteSchedule(id) {
  if (!confirm('删除这个定时任务？')) return;
  if (SCH.editing === id) SCH.editing = null;
  try { await api('/api/schedules', { action: 'delete', id }); }
  catch (e) { alert(e.message); }
  await loadSchedules();
}

async function runScheduleNow(id) {
  let r;
  try { r = await api('/api/schedules', { action: 'run_now', id }); }
  catch (e) { alert(e.message); return; }
  if (r.warning) alert(r.warning);
  R.cur = r.id; R.since = 0;
  $('rLog').textContent = '';
  switchTab('run');
  await monitorStartedRun(r.id);
}

async function monitorStartedRun(id) {
  startPolling();
  try {
    await loadRuns();
    if (R.cur === id) setOutputTitle(id);
  } catch (e) {
    log(`运行 ${id} 已启动，列表刷新失败，请勿重复启动：${e.message}`);
  }
}

/* 选项目 → 带出它的配置与自己的 tasks_* 目录 */
async function onProjectChange() {
  const revision = ++R.projectRevision;
  const oldStudent = R.project?.student;
  const project = R.projects[Number($('rProject').value)] || null;
  R.project = project;
  R.photos = [];
  $('rPhoto').innerHTML = '<option value="">（不提供）</option>';
  $('rPhoto').value = '';
  renderDetectOptions();
  if (!project || oldStudent !== project.student) {
    $('rMode').value = 'dry';
    $('rSaveToken').checked = false;
  }
  const fs = $('rFolder');
  const dirs = project?.task_dirs || [];
  fs.innerHTML = dirs.map(d =>
    `<option value="${d.name}">${d.name}（${d.files} 个表）</option>`).join('') ||
    '<option value="">（该项目下没有任务表目录）</option>';
  fs.value = (dirs.find(d => d.name === 'tasks_else') || dirs[0])?.name || '';
  const tasks = onFolderChange();
  if (!project) {
    $('rHint').textContent = '未找到可用的账号项目';
    return tasks;
  }
  const student = project.student;
  try {
    const j = await api('/api/images?student=' + encodeURIComponent(student));
    if (revision !== R.projectRevision) return;
    R.photos = j.images.map(im => ({student, name: im.name, stem: im.stem,
                                  ann: im.annotation?.state !== 'missing'}));
    $('rPhoto').innerHTML = '<option value="">（不提供）</option>' +
      R.photos.map((p, i) => `<option value="${i}">${escHtml(p.name)}${p.ann ? '' : ' · 无标注'}</option>`).join('');
  } catch (e) {
    if (revision === R.projectRevision) log('读取当前账号照片失败：' + e.message);
  }
  await tasks;
}

async function onFolderChange() {
  const revision = ++R.folderRevision;
  R.folder = $('rFolder').value;
  R.taskFile = '';
  R.multiTask = false;
  const ts = $('rTask');
  ts.disabled = true;
  ts.innerHTML = '<option value="">（无）</option>';
  ts.value = '';
  if (R.project && R.folder) {
    try {
      const j = await api(`/api/tasks?project=${encodeURIComponent(R.project.path)}` +
                          `&folder=${encodeURIComponent(R.folder)}`);
      if (revision !== R.folderRevision) return;
      const tasks = j.tasks.filter(t => !t.error);
      ts.innerHTML = tasks.map(t =>
        `<option value="${escHtml(t.file)}">${escHtml(t.file)} · ${t.mileage}km · ${t.duration}s · 配速${t.pace}</option>`
      ).join('') || '<option value="">（该目录下没有表）</option>';
      ts.disabled = !tasks.length;
      R.taskFile = ts.value || '';
      R.multiTask = tasks.length > 1;
    } catch (e) {
      if (revision !== R.folderRevision) return;
      log('读取任务表失败：' + e.message);
    }
  }
  renderConfigHint();
  previewCmd();
}

/* 项目自带配置就是它 config.ini：不再有"另选配置"，避免串号 */
function projectConfigPath() {
  return R.project ? (R.project.config || (R.project.path + '\\config.ini')) : '';
}

function renderConfigHint() {
  const p = R.project;
  if (!p) return;
  const td = (p.task_dirs || []).map(d => `${d.name}(${d.files})`).join('、') || '无';
  const nodeLabel = escHtml(p.node_name || '本机直连');
  const nodeBadge = p.node_enabled === false
    ? `<span class="badge b-warn">节点：${nodeLabel}（已停用）</span>`
    : `<span class="badge b-dim">节点：${nodeLabel}</span>`;
  $('rHint').innerHTML =
    (p.token ? '<span class="badge b-ok">token 已就绪</span> '
             : '<span class="badge b-warn">token 为空</span> 真实运行前需点『登录』；离线演练不需要 ') +
    nodeBadge + ' ' +
    `<a href="javascript:void(0)" onclick="switchTab('nodes')" style="font-size:12px">切换节点</a>` +
    `<div class="hint" style="margin-top:6px">
       项目：${escHtml(p.path)}<br>
       配置：${escHtml(p.config || '（缺 config.ini）')}<br>
       账号：${escHtml(p.student || '—')}　学校：${escHtml(p.school || '—')}　设备：${escHtml(p.device || '—')}<br>
       出口代理：${escHtml(p.proxy || 'direct')}<br>
       任务表目录：${escHtml(td)}${R.multiTask ? '<br>⚠ 该目录有多个表，项目将<b>随机</b>挑一个' : ''}
     </div>`;
}

function renderDetectOptions() {
  const i = $('rPhoto').value;
  const sel = $('rDetect');
  if (i === '') { sel.innerHTML = '<option value="">—</option>'; return; }
  const p = R.photos[Number(i)];
  sel.innerHTML = `<option value="${p.student}/${p.stem}.json">${p.stem}.json` +
    `${p.ann ? '' : '（不存在，需先生成）'}</option>`;
}

function onModeChange() {
  const real = $('rMode').value === 'real';
  $('rHint').style.opacity = 1;
  renderConfigHint();
  previewCmd();
  if (real) log('已切到真实运行模式：会创建服务端记录，且使手机 App 会话失效', 'warn');
}

function runOptions() {
  const i = $('rPhoto').value;
  const p = i === '' ? null : R.photos[Number(i)];
  return {
    mode: $('rMode').value,
    project: R.project ? R.project.path : '',
    student: R.project ? R.project.student : '',
    task_folder: R.folder || null,        // -t 指向该学号自己的 tasks_* 目录
    task_file: $('rTask').value || null,
    drift: $('rDrift').checked,
    face_student: p ? p.student : null,
    face_photo: p ? p.name : null,
    face_stem: p ? p.stem : null,
    save_token: $('rSaveToken').checked,
  };
}

/* 前端只做"预览"用途的命令行拼接；真正执行由后端 _main_argv 生成，避免两处逻辑分叉 */
function previewCmd() {
  const o = runOptions();
  if (!R.project) { $('rCmd').textContent = ''; return; }
  const p = $('rPhoto').value === '' ? null : R.photos[Number($('rPhoto').value)];
  const parts = ['python main.py', '-f config.ini'];
  if (o.mode === 'dry') parts.push('--dry-run --dry-home <fixture>');
  else parts.push('-a');
  if (o.task_folder) parts.push(`-t ${o.task_folder}/   # ${o.task_file || '该目录'}`);
  if (o.drift) parts.push('-d');
  if (p) parts.push(`--face-photo <照片根>/${p.student}/${p.name}`);
  if (p) parts.push(`--face-detection <标注根>/${p.student}/${p.stem}.json`);
  if (o.mode === 'real') parts.push('--login-retries 2 --login-retry-delay 3' + (o.save_token ? ' --reauth-save-token' : ''));
  $('rCmd').textContent = `cd ${R.project.name}  &&  ` + parts.join(' ');
}

async function startRun() {
  const o = runOptions();
  if (!R.project) { alert('先选账号项目'); return; }
  if (!R.folder) { alert('该项目下没有 tasks_* 任务表目录'); return; }
  if ($('rTask').disabled) { alert('请等任务表加载成功后再启动'); return; }
  if (o.mode === 'real' && !confirm(
      `真实运行（账号 ${R.project.student || R.project.name}）会：\n` +
      '· 在服务端创建跑步记录\n· 上传轨迹与（可能）人脸比对\n' +
      '· 使该账号手机 App 的登录会话失效\n\n确定启动？')) return;
  try {
    const r = await api('/api/runs', { action: 'start', ...o });
    log('▶ 已启动 ' + r.id + (r.note ? '（' + r.note + '）' : ''));
    if (r.warning) alert(r.warning);
    R.cur = r.id; R.since = 0;
    $('rLog').textContent = '';
    $('rOutTitle').textContent = '（' + r.id + '）';
    await monitorStartedRun(r.id);
  } catch (e) { alert('启动失败：' + e.message); }
}

/* 运行实例的日期和时间使用服务端时区，兼容未声明时区的旧版服务。 */
function fmtRunTime(ts) {
  return R.timeZoneOffset === null ? fmtTs(ts) : fmtTsIn(ts, R.timeZoneOffset);
}

function runDateLabel(key) {
  if (!key) return '未知日期';
  const today = fmtRunTime(Date.now() / 1000).slice(0, 10);
  const previous = new Date(today + 'T00:00:00Z');
  previous.setUTCDate(previous.getUTCDate() - 1);
  const yesterday = previous.toISOString().slice(0, 10);
  const dayOfWeek = new Date(key + 'T00:00:00Z').getUTCDay();
  const week = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][dayOfWeek];
  const rel = key === today ? '今天 · ' : (key === yesterday ? '昨天 · ' : '');
  return `${rel}${key} ${week}`;
}

/* 分组日期优先用服务端的 day。 */
function runGroupKey(r) {
  const day = r && typeof r.day === 'string' ? r.day.trim() : '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(day)) return day;
  const started = fmtRunTime(r && r.started);
  return started === '—' ? '' : started.slice(0, 10);
}

function groupRunsByDate(runs) {
  const list = (Array.isArray(runs) ? runs : []).slice().sort((a, b) => {
    const ak = runGroupKey(a);
    const bk = runGroupKey(b);
    if (ak !== bk) {
      if (!ak) return 1;
      if (!bk) return -1;
      return ak < bk ? 1 : -1;
    }
    const as = Number(a && a.started);
    const bs = Number(b && b.started);
    if (Number.isFinite(as) && Number.isFinite(bs) && as !== bs) return bs - as;
    return String((b && b.id) || '').localeCompare(String((a && a.id) || ''), undefined, { numeric: true });
  });
  const groups = [];
  for (const r of list) {
    const key = runGroupKey(r);
    const last = groups[groups.length - 1];
    if (!last || last.key !== key) groups.push({ key, label: runDateLabel(key), runs: [r] });
    else last.runs.push(r);
  }
  return groups;
}

function toggleRunGroup(key) {
  const k = String(key || '');
  if (R.foldedDates.has(k)) R.foldedDates.delete(k);
  else R.foldedDates.add(k);
  renderRunList();
}

function renderRunList() {
  const box = $('rList');
  if (!box) return;
  const scroll = box.scrollTop;
  if (!R.runs || !R.runs.length) {
    box.innerHTML = '<div class="hint">还没有运行记录。选择配置与任务表后，点击“启动运行”。</div>';
    return;
  }
  box.innerHTML = groupRunsByDate(R.runs).map(g => {
    const folded = R.foldedDates.has(g.key);
    const domId = 'rungroup-' + (g.key || 'unknown');
    return `
    <section class="rungroup${folded ? ' is-folded' : ''}">
      <h5 class="rungroup-h">
        <button type="button" class="rungroup-toggle" aria-expanded="${folded ? 'false' : 'true'}" aria-controls="${domId}" onclick="toggleRunGroup('${g.key}')">
          <span class="rungroup-caret" aria-hidden="true"></span>
          <span>${g.label}</span>
          <span class="count">${g.runs.length} 条</span>
        </button>
      </h5>
      <div class="rungroup-body" id="${domId}"${folded ? ' hidden' : ''}>
      ${g.runs.map(r => `
    <div class="runitem ${r.id === R.cur ? 'active' : ''}" onclick="viewRun('${r.id}')">
      <span class="st st-${r.status}">${statusLabel(r)}</span>
      <div class="run-description">
        <div>${r.id}　<span class="meta">${r.mode === 'dry' ? '离线演练' : '真实运行'}</span>${
          r.failover_from
            ? ` <span class="badge b-warn" title="主节点触发 HTTP 405，已自动故障切换">${escHtml(r.failover_from)} → ${escHtml(r.node_name || '')}</span>`
            : (r.node_name ? ` <span class="badge b-dim">${escHtml(r.node_name)}</span>` : '')
        }</div>
        <div class="meta">${r.project || ''} · ${r.task_folder || '?'}/${r.task_file || '随机'}
          · ${r.elapsed}s${r.returncode !== null ? ' · 退出码 ' + r.returncode : ''}</div>
        <div class="meta">开始 ${fmtRunTime(r.started)}${r.ended ? ' · 结束 ' + fmtRunTime(r.ended) : ''}</div>
      </div>
      ${r.status === 'running'
        ? `<button class="danger" onclick="event.stopPropagation();stopRun('${r.id}')">停止</button>`
        : ''}
    </div>`).join('')}
      </div>
    </section>`;
  }).join('');
  box.scrollTop = scroll;
}

async function loadRuns() {
  const j = await api('/api/runs');
  R.runs = j.runs;
  const offset = j.time_zone?.offset_minutes;
  R.timeZoneOffset = Number.isInteger(offset) ? offset : null;
  renderRunList();
}

function statusLabel(r) {
  const base = { running: '运行中', done: '已完成', failed: '失败', stopped: '已停止' }[r.status] || r.status;
  return r.verdict ? base + '·' + r.verdict : base;
}

/* 输出面板标题带上该实例的运行开始时间 */
function setOutputTitle(id) {
  const run = R.runs.find(r => r.id === id);
  $('rOutTitle').textContent = '（' + id
    + (run && run.started ? ' · 开始 ' + fmtRunTime(run.started) : '') + '）';
}

function viewRun(id) {
  R.cur = id; R.since = 0;
  $('rLog').textContent = '';
  setOutputTitle(id);
  loadRuns();
  pollRun(true);
  startPolling();
}

async function pollRun(reset) {
  const id = R.cur, since = R.since;
  if (!id || (!reset && R.pending === id)) return;
  const ticket = Symbol();
  R.ticket = ticket;
  R.pending = id;
  try {
    const j = await api(`/api/run?id=${id}&since=${since}`);
    if (R.cur !== id || R.ticket !== ticket) return;
    if (j.since > since) log(`运行 ${id} 的前 ${j.since - since} 行日志已滚动清理`);
    if (j.warning && R.warning !== id) { log(j.warning); R.warning = id; }
    R.since = j.total_lines;
    if (j.lines && j.lines.length) {
      const el = $('rLog');
      const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 30;
      for (const line of j.lines) {
        const d = document.createElement('div');
        if (/✘|错误|失败|Traceback|Error|业务拒绝|停止/.test(line)) d.className = 'err';
        else if (/✅|通过|成功|完成/.test(line)) d.className = 'ok';
        else if (/⚠|warning|提示/.test(line)) d.className = 'warn';
        d.textContent = line;
        el.appendChild(d);
      }
      while (el.childElementCount > 3000) el.firstElementChild.remove();
      if (atBottom) el.scrollTop = el.scrollHeight;
    }
    if (j.status !== 'running') {
      stopPolling();
      await loadRuns();
      log(`运行 ${id} 结束：${statusLabel(j)}` + (j.returncode !== null ? `（退出码 ${j.returncode}）` : ''));
    }
  } catch (e) {
    if (R.cur === id && R.ticket === ticket) { stopPolling(); log('读取运行输出失败：' + e.message); }
  } finally {
    if (R.ticket === ticket) R.pending = null;
  }
}

function startPolling() { stopPolling(); R.timer = setInterval(() => pollRun(), 1200); }
function stopPolling() { if (R.timer) { clearInterval(R.timer); R.timer = null; } }

async function stopRun(id) {
  if (!confirm(`停止 ${id}？\n\n注意：半途停止可能留下未完成的服务端记录（需在 App 里删除）。`)) return;
  await api('/api/runs', { action: 'stop', id });
  log('⏹ 已请求停止 ' + id, 'warn');
  await loadRuns();
}

async function clearRuns() {
  try {
    await api('/api/runs', { action: 'clear' });
    log('已清理结束的实例记录');
  } catch (error) {
    log('清理实例记录失败：' + error.message, 'err');
  }
  await loadRuns();
}

async function doLogin() {
  const revision = R.projectRevision;
  const c = projectConfigPath();
  if (!c) { $('rHint').innerHTML = '<span class="badge b-warn">请先选择账号项目</span>'; return; }
  $('rHint').innerHTML = '<span class="badge b-dim">准备登录…</span>';
  if (!confirm('登录会让手机 App 的会话失效（同账号多客户端的固有代价）。继续？')) return;
  $('rHint').innerHTML = '<span class="badge b-dim">登录中…</span>';
  try {
    const r = await api('/api/runs', { action: 'login', student: R.project.student,
      save_token: $('rSaveToken').checked });
    if (revision !== R.projectRevision) return;
    const nodeName = (r.node && r.node.name) ? r.node.name : '';
    const nodeNote = r.failover_from
      ? `（${escHtml(r.failover_from)} 405 → 自动经 ${escHtml(nodeName)} 登录）`
      : (nodeName ? `（节点：${escHtml(nodeName)}）` : '');
    $('rHint').innerHTML = r.ok
      ? `<span class="badge b-ok">登录成功${r.saved ? '，已写回配置' : '（仅验证，未保存令牌）'}${nodeNote}</span>`
      : `<span class="badge b-bad">登录失败</span> ${escHtml(r.error || '')}`;
    log(r.ok ? `✅ 登录成功${r.failover_from ? `（${r.failover_from} 405 → ${nodeName}）` : (nodeName ? `（节点：${nodeName}）` : '')}`
             : '❌ 登录失败：' + (r.error || ''));
    await loadRunOptions();
  } catch (e) {
    if (revision !== R.projectRevision) return;
    $('rHint').textContent = '登录请求失败：' + e.message;
  }
}

async function loadTasks() {
  try {
    const j = await api('/api/tasks');
    T.tasks = j.tasks;
    T.split = j.split_count;
    $('taskDir').textContent = `目录：${j.dir}　（每批 ${j.split_count} 点）`;
    const tb = $('trows');
    tb.innerHTML = '';
    if (!T.tasks.length) {
      tb.innerHTML = `<tr><td colspan="8" class="hint" style="padding:18px">
        该目录下没有任务表。可点右上角"导入任务表"，或把 --tasks 指向项目的 tasks_fch</td></tr>`;
      return;
    }
    for (const t of T.tasks) {
      const tr = document.createElement('tr');
      if (t.error) {
        tr.innerHTML = `<td>${t.file}</td><td colspan="6" class="detail" style="color:#ff5c5c">${t.error}</td>
          <td><button class="danger" onclick="deleteTask('${t.file}')">删除</button></td>`;
        tb.appendChild(tr);
        continue;
      }
      const grp = t.group || '';
      let grpBadge = '';
      if (grp === 'female') {
        grpBadge = `<span class="badge b-warn" style="cursor:pointer" title="当前为女组，点击切换为未分组" onclick="setTaskGroup('${t.file}','')">女组</span>`;
      } else if (grp === 'male') {
        grpBadge = `<span class="badge b-ok" style="cursor:pointer" title="当前为男组，点击切换为女组" onclick="setTaskGroup('${t.file}','female')">男组</span>`;
      } else {
        grpBadge = `<span class="badge b-dim" style="cursor:pointer" title="未分组，点击手动设为男组" onclick="setTaskGroup('${t.file}','male')">未分组</span>`;
      }
      tr.innerHTML = `
        <td><div>${t.file}</div>
            <div class="mono" style="color:#9aa3b5">${t.raType || ''} · raId=${t.raId ?? '—'}
              · ${t.studentId || '—'}</div></td>
        <td>${grpBadge}</td>
        <td>${t.mileage ?? '—'} km<br><span class="hint">${t.duration ?? '—'} s
              ${t.avg_speed_kmh ? '· ' + t.avg_speed_kmh + ' km/h' : ''}</span></td>
        <td>${t.pace ?? '—'}<br><span class="hint">${t.cadence ?? '—'} 步/分</span></td>
        <td>${t.points}<br><span class="hint">${(t.bytes / 1024).toFixed(0)} KB</span></td>
        <td>${t.fence}</td>
        <td id="tv-${t.file}"><span class="hint">未校验</span></td>
        <td>
          <button onclick="openTask('${t.file}')">查看 / 派生</button>
          <button onclick="validateTask('${t.file}')">校验</button>
          <button class="danger" onclick="deleteTask('${t.file}')">删除</button>
        </td>`;
      tb.appendChild(tr);
    }
    log(`已加载任务表：${T.tasks.length} 个`);
  } catch (e) { log('加载任务表失败：' + e.message); }
}

function setTaskVal(file, html, cls) {
  const el = $('tv-' + file);
  if (el) el.innerHTML = `<span class="badge ${cls}">${html}</span>`;
}

async function validateTask(file) {
  const name = file || (T.cur && T.cur.summary.file);
  if (!name) return;
  setTaskVal(name, '校验中…', 'b-dim');
  try {
    const r = await api('/api/task', { action: 'validate', name });
    const cls = r.ok ? (r.warnings.length ? 'b-warn' : 'b-ok') : 'b-bad';
    const label = r.ok ? (r.warnings.length ? `通过(${r.warnings.length}提示)` : '通过') : '不通过';
    setTaskVal(name, label, cls);
    if (T.cur && T.cur.summary.file === name) renderValidation(r);
    return r;
  } catch (e) { setTaskVal(name, '出错', 'b-bad'); log('校验失败：' + e.message); }
}

async function batchValidateTasks() {
  const ok = T.tasks.filter(t => !t.error).map(t => t.file);
  if (!ok.length) return;
  log(`▶ 批量校验 ${ok.length} 个任务表…`);
  let pass = 0, warn = 0, fail = 0;
  for (const f of ok) {
    const r = await validateTask(f);
    if (!r) continue;
    if (!r.ok) fail++; else if (r.warnings.length) warn++; else pass++;
  }
  log(`✔ 校验完成：通过 ${pass} / 有提示 ${warn} / 不通过 ${fail}`);
}

async function setTaskGroup(file, group) {
  try {
    const r = await api('/api/task', { action: 'set_group', name: file, group });
    log(`已将任务表 ${file} 手动设为 ${r.group_label || '未分组'}`);
    await loadTasks();
  } catch (e) { alert('设置组别失败：' + e.message); }
}

async function changeCurrentTaskGroup(group) {
  if (!T.cur || !T.cur.summary || !T.cur.summary.file) return;
  const file = T.cur.summary.file;
  try {
    const r = await api('/api/task', { action: 'set_group', name: file, group });
    T.cur.summary.group = r.group || '';
    T.cur.summary.group_label = r.group_label || '未分组';
    $('taskMeta').textContent =
      `${T.cur.summary.points} 点 · ${T.cur.summary.mileage} km · ${T.cur.summary.duration}s · 配速 ${T.cur.summary.pace} · 步频 ${T.cur.summary.cadence} · 围栏 ${T.cur.summary.fence} · ${T.cur.summary.group_label}`;
    log(`已将任务表 ${file} 手动设为 ${T.cur.summary.group_label}`);
    await loadTasks();
  } catch (e) { alert('设置组别失败：' + e.message); }
}

async function openTask(file) {
  const r = await api('/api/task?name=' + encodeURIComponent(file));
  T.cur = r;
  $('taskTitle').textContent = file;
  const s = r.summary;
  $('taskMeta').textContent =
    `${s.points} 点 · ${s.mileage} km · ${s.duration}s · 配速 ${s.pace} · 步频 ${s.cadence} · 围栏 ${s.fence} · ${s.group_label || '未分组'}`;
  if ($('taskDlgGroup')) $('taskDlgGroup').value = s.group || '';
  $('genName').value = file.replace(/\.json$/i, '') + '_new.json';
  $('genPace').value = '';
  $('genDrift').value = '';
  $('genSeed').value = '';
  $('genOut').innerHTML = '';
  drawTaskChart(r.curves);
  renderValidation(r.validation);
  $('taskDlg').showModal();
}

function renderValidation(v) {
  if (!v) { $('taskVal').innerHTML = ''; return; }
  const badge = v.ok ? (v.warnings.length ? 'b-warn' : 'b-ok') : 'b-bad';
  const label = v.ok ? (v.warnings.length ? `通过（${v.warnings.length} 条提示）` : '通过') : '不通过';
  let html = `<div class="badge ${badge}">${label}</div>`;
  if (v.errors.length) {
    html += '<ul style="margin:8px 0 0;padding-left:18px;color:#ff5c5c">'
      + v.errors.map(e => `<li>${e}</li>`).join('') + '</ul>';
  }
  if (v.warnings.length) {
    html += '<ul style="margin:8px 0 0;padding-left:18px;color:#ffb020">'
      + v.warnings.map(e => `<li>${e}</li>`).join('') + '</ul>';
  }
  const st = v.stats || {};
  const rows = Object.entries(st).filter(([, val]) =>
    val !== null && !Array.isArray(val)).map(([k, val]) => `<b>${k}</b><span class="mono">${val}</span>`);
  if (rows.length) html += `<div class="kv" style="margin-top:10px">${rows.join('')}</div>`;
  if (st.runMileage_range) {
    html += `<div class="hint">里程 ${st.runMileage_range[0]} → ${st.runMileage_range[1]} m；
      时间 ${st.runTime_range[0]} → ${st.runTime_range[1]} s；
      步数 ${st.runStep_range[0]} → ${st.runStep_range[1]}</div>`;
  }
  $('taskVal').innerHTML = html;
}

function drawTaskChart(c) {
  const cv = $('taskChart');
  const g = cv.getContext('2d');
  const W = cv.width, H = cv.height, PAD = 34;
  g.clearRect(0, 0, W, H);
  g.fillStyle = '#0b0d13'; g.fillRect(0, 0, W, H);
  const n = c.t.length;
  if (!n) return;
  const series = [
    { data: c.speed, color: '#4c8dff', label: '速度' },
    { data: c.mileage, color: '#39d98a', label: '里程' },
    { data: c.step, color: '#ffb020', label: '步数' },
  ];
  for (const s of series) {
    const vals = s.data.filter(v => typeof v === 'number');
    if (!vals.length) continue;
    const lo = Math.min(...vals), hi = Math.max(...vals), span = (hi - lo) || 1;
    g.beginPath();
    s.data.forEach((v, i) => {
      if (typeof v !== 'number') return;
      const x = PAD + (W - PAD - 8) * (n === 1 ? 0 : i / (n - 1));
      const y = H - PAD - (H - PAD - 12) * ((v - lo) / span);
      i ? g.lineTo(x, y) : g.moveTo(x, y);
    });
    g.strokeStyle = s.color; g.lineWidth = 1.6; g.stroke();
  }
  g.fillStyle = '#9aa3b5'; g.font = '11px Consolas';
  g.fillText(`0`, PAD - 8, H - PAD + 14);
  g.fillText(`${c.points_used}/${c.points_total} 点（降采样）`, PAD, H - 8);
}

async function generateTask() {
  if (!T.cur) return;
  const body = {
    action: 'generate', name: T.cur.summary.file,
    new_name: $('genName').value.trim(),
    target_pace: $('genPace').value ? parseFloat($('genPace').value) : null,
    drift_deg: $('genDrift').value ? parseFloat($('genDrift').value) : null,
    seed: $('genSeed').value ? parseInt($('genSeed').value, 10) : null,
    rebuild_mileage: $('genRebuild').checked,
  };
  if (!body.new_name) { alert('请填新文件名'); return; }
  try {
    const r = await api('/api/task', body);
    $('genOut').innerHTML = `<div class="badge b-ok">已生成 ${r.summary.file}</div>`
      + '<ul style="margin:8px 0 0;padding-left:18px">'
      + (r.notes || []).map(x => `<li>${x}</li>`).join('') + '</ul>'
      + `<div class="hint" style="margin-top:6px">新表：${r.summary.mileage} km · `
      + `${r.summary.duration}s · 配速 ${r.summary.pace} · 步频 ${r.summary.cadence}</div>`;
    renderValidation(r.validation);
    log(`🧬 已生成任务表 ${r.summary.file}`);
    await loadTasks();
  } catch (e) {
    $('genOut').innerHTML = `<div class="badge b-bad">生成失败</div>
      <div class="detail" style="color:#ff5c5c;margin-top:6px">${e.message}</div>`;
  }
}

async function copyTask() {
  if (!T.cur) return;
  const n = prompt('复制为：', T.cur.summary.file.replace(/\.json$/i, '_copy.json'));
  if (!n) return;
  try {
    await api('/api/task', { action: 'copy', name: T.cur.summary.file, new_name: n });
    log('已复制为 ' + n); $('taskDlg').close(); await loadTasks();
  } catch (e) { alert(e.message); }
}

async function renameTask() {
  if (!T.cur) return;
  const n = prompt('改名为：', T.cur.summary.file);
  if (!n || n === T.cur.summary.file) return;
  try {
    await api('/api/task', { action: 'rename', name: T.cur.summary.file, new_name: n });
    log(`已改名 ${T.cur.summary.file} → ${n}`); $('taskDlg').close(); await loadTasks();
  } catch (e) { alert(e.message); }
}

async function deleteTask(file) {
  const name = file || (T.cur && T.cur.summary.file);
  if (!name) return;
  if (!confirm(`删除任务表 ${name}？不可撤销。`)) return;
  try {
    await api('/api/task', { action: 'delete', name });
    log('🗑 已删除任务表 ' + name);
    if (T.cur && T.cur.summary.file === name) $('taskDlg').close();
    await loadTasks();
  } catch (e) { alert(e.message); }
}

async function toProject() {
  if (!T.cur) return;
  try {
    const r = await api('/api/task', { action: 'to_project', name: T.cur.summary.file });
    log('📤 已送入项目目录：' + r.path);
    alert('已复制到项目打表目录：\n' + r.path + '\n\n可直接用 main.py -t 指向该目录运行。');
  } catch (e) {
    if (/已存在/.test(e.message) && confirm(e.message + '\n\n覆盖？')) {
      const r = await api('/api/task',
        { action: 'to_project', name: T.cur.summary.file, overwrite: true });
      log('📤 已覆盖并送入：' + r.path);
    } else alert(e.message);
  }
}

async function uploadTasks(input) {
  const files = [...input.files];
  input.value = '';
  if (!files.length) return;
  const status = $('taskImportStatus');
  let success = 0, failed = 0, skipped = 0;
  status.textContent = `正在导入 ${files.length} 个文件…`;
  for (const f of files) {
    try {
      const data = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(fr.result);
        fr.onerror = fr.onabort = () => reject(fr.error || new Error('文件读取中断'));
        fr.readAsDataURL(f);
      });
      const body = { action: 'upload', name: f.name, data };
      try {
        await api('/api/task', body);
      } catch (e) {
        if (!/^已存在[:：]/.test(e.message)) throw e;
        if (!confirm(`${f.name} 已存在，覆盖？`)) {
          skipped++;
          log('已跳过 ' + f.name);
          continue;
        }
        await api('/api/task', { ...body, overwrite: true });
      }
      success++;
      log('⬆ 已导入任务表 ' + f.name);
    } catch (e) {
      failed++;
      log(`⚠ ${f.name} 未导入：${e.message}`);
    }
  }
  status.textContent = `导入完成：成功 ${success}，失败 ${failed}，跳过 ${skipped}`;
  log(status.textContent);
  await loadTasks();
}

/* ================================================================ 地图配置与多提供商支持 */
const MAP_LAYERS = {
  amap: [
    { value: 'normal', name: '标准矢量街道图 (默认)', desc: '高德官方标准矢量街道底图' },
    { value: 'satellite', name: '卫星遥感影像图', desc: '纯高精卫星航拍遥感影像' },
    { value: 'hybrid', name: '卫星混合图 (含路网标注)', desc: '卫星遥感影像叠加路网与地名注记' },
    { value: 'dark', name: '极客夜间暗色地图', desc: '深色炫酷主题，夜间视觉效果极佳' }
  ],
  baidu: [
    { value: 'normal', name: '标准矢量街道图 (默认)', desc: '百度标准 2D 街道地图' },
    { value: 'satellite', name: '卫星遥感影像图', desc: '纯卫星遥感航拍影像' },
    { value: 'hybrid', name: '卫星混合图 (含路网标注)', desc: '卫星航拍底图叠加路网注记' }
  ],
  tencent: [
    { value: 'normal', name: '标准矢量街道图 (默认)', desc: '腾讯 WebGL 经典街道矢量底图' },
    { value: 'satellite', name: '卫星航拍遥感图', desc: '腾讯卫星遥感影像底图' },
    { value: 'dark', name: '极夜墨渊暗色地图', desc: '官方 Style1 深色夜间个性化底图' }
  ],
  osm: [
    { value: 'normal', name: 'OpenStreetMap 官方标准街道图', desc: '全球开源社区开放标准街道矢量瓦片' },
    { value: 'satellite', name: 'Esri World Imagery 卫星影像', desc: 'Esri ArcGIS 全球高分辨率卫星影像' },
    { value: 'carto_light', name: 'CartoDB Positron 极简浅色底图', desc: '极简清新灰白色调底图' },
    { value: 'carto_dark', name: 'CartoDB Dark Matter 极客深色底图', desc: '暗色高对比度现代底图' },
    { value: 'topo', name: 'OpenTopoMap 等高线地形图', desc: '包含地貌渲染与等高线的地形底图' }
  ]
};

const MAP_SYSTEM = {
  config: {
    provider: 'amap',
    map_type: 'normal',
    amap_key: '',
    amap_security_code: '',
    baidu_ak: '',
    tencent_key: '',
    osm_tile_url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    fallback_canvas: true
  },
  loaders: {
    amap: null,
    baidu: null,
    tencent: null,
    leaflet: null
  },
  instances: {
    route: null,
    history: null,
    test: null
  },
  currentProvider: {
    route: null,
    history: null,
    test: null
  }
};

function updateMapTypeOptions(provider, preferredType) {
  const sel = $('cfg_map_type');
  if (!sel) return;
  const layers = MAP_LAYERS[provider] || MAP_LAYERS.amap;
  sel.innerHTML = layers.map(l => `<option value="${l.value}">${l.name}</option>`).join('');
  const matched = layers.some(l => l.value === preferredType);
  const targetVal = matched ? preferredType : layers[0].value;
  sel.value = targetVal;
  MAP_SYSTEM.config.map_type = targetVal;
  updateMapTypeDesc(provider, targetVal);
}

function updateMapTypeDesc(provider, typeVal) {
  const descEl = $('mapTypeDesc');
  if (!descEl) return;
  const layers = MAP_LAYERS[provider] || MAP_LAYERS.amap;
  const cur = layers.find(l => l.value === typeVal) || layers[0];
  descEl.textContent = cur ? `(${cur.desc})` : '';
}

function onMapTypeChanged(typeVal) {
  const provider = MAP_SYSTEM.config.provider || 'amap';
  MAP_SYSTEM.config.map_type = typeVal;
  updateMapTypeDesc(provider, typeVal);
  cacheMapPreferences(MAP_SYSTEM.config);
}

function mapPreferences(config) {
  const {provider, map_type, fallback_canvas} = config;
  return {provider, map_type, fallback_canvas};
}

function cacheMapPreferences(config) {
  try {
    localStorage.setItem('yun_map_config', JSON.stringify(mapPreferences(config)));
  } catch (_) { /* Browser storage is optional. */ }
}

const ROUTE = { meta: null, last: null, map: null, historyMap: null, mapKey: '', amapPromise: null };

function gcj02ToBd09(lng, lat) {
  const z = Math.sqrt(lng * lng + lat * lat) + 0.00002 * Math.sin(lat * Math.PI * 3000.0 / 180.0);
  const theta = Math.atan2(lat, lng) + 0.000003 * Math.cos(lng * Math.PI * 3000.0 / 180.0);
  return [z * Math.cos(theta) + 0.0065, z * Math.sin(theta) + 0.006];
}

function loadAmap(mapKey, securityCode) {
  const key = (mapKey || MAP_SYSTEM.config.amap_key || '').trim();
  const sec = (securityCode || MAP_SYSTEM.config.amap_security_code || '').trim();
  if (sec) window._AMapSecurityConfig = { securityJsCode: sec };
  if (!key) return Promise.reject(new Error('当前未配置高德 map_key / Web API Key'));
  if (window.AMap) return Promise.resolve(window.AMap);
  if (ROUTE.amapPromise) return ROUTE.amapPromise;
  ROUTE.amapPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(key)}`;
    script.onload = () => window.AMap ? resolve(window.AMap) : reject(new Error('高德 API 未提供 AMap'));
    script.onerror = () => reject(new Error('高德地图脚本加载失败'));
    document.head.appendChild(script);
  });
  return ROUTE.amapPromise;
}

function loadBaiduMap(ak) {
  const key = (ak || MAP_SYSTEM.config.baidu_ak || '').trim();
  if (!key) return Promise.reject(new Error('未配置百度地图 AK'));
  if (window.BMap) return Promise.resolve(window.BMap);
  if (MAP_SYSTEM.loaders.baidu) return MAP_SYSTEM.loaders.baidu;
  MAP_SYSTEM.loaders.baidu = new Promise((resolve, reject) => {
    const cb = '__bmap_cb_' + Date.now();
    window[cb] = () => {
      delete window[cb];
      if (window.BMap) resolve(window.BMap);
      else reject(new Error('百度地图 API 未正确导出 BMap'));
    };
    const script = document.createElement('script');
    script.src = `https://api.map.baidu.com/api?v=3.0&ak=${encodeURIComponent(key)}&callback=${cb}`;
    script.onerror = () => {
      delete window[cb];
      reject(new Error('百度地图脚本加载失败，请检查 AK 及其 Referer 白名单'));
    };
    document.head.appendChild(script);
  });
  return MAP_SYSTEM.loaders.baidu;
}

function loadTencentMap(key) {
  const k = (key || MAP_SYSTEM.config.tencent_key || '').trim();
  if (!k) return Promise.reject(new Error('未配置腾讯地图 Key'));
  if (window.TMap) return Promise.resolve(window.TMap);
  if (MAP_SYSTEM.loaders.tencent) return MAP_SYSTEM.loaders.tencent;
  MAP_SYSTEM.loaders.tencent = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = `https://map.qq.com/api/gljs?v=1.exp&key=${encodeURIComponent(k)}`;
    script.onload = () => window.TMap ? resolve(window.TMap) : reject(new Error('腾讯 API 未提供 TMap'));
    script.onerror = () => reject(new Error('腾讯地图脚本加载失败，请检查 Key 与权限'));
    document.head.appendChild(script);
  });
  return MAP_SYSTEM.loaders.tencent;
}

function loadLeaflet() {
  if (window.L) return Promise.resolve(window.L);
  if (MAP_SYSTEM.loaders.leaflet) return MAP_SYSTEM.loaders.leaflet;
  MAP_SYSTEM.loaders.leaflet = new Promise((resolve, reject) => {
    if (!document.querySelector('link[data-leaflet]')) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.dataset.leaflet = '1';
      link.href = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css';
      document.head.appendChild(link);
    }
    const script = document.createElement('script');
    script.src = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';
    script.onload = () => window.L ? resolve(window.L) : reject(new Error('Leaflet 未提供 L 对象'));
    script.onerror = () => reject(new Error('Leaflet 脚本加载失败'));
    document.head.appendChild(script);
  });
  return MAP_SYSTEM.loaders.leaflet;
}

async function getEffectiveAmapKey() {
  if (MAP_SYSTEM.config.amap_key) return MAP_SYSTEM.config.amap_key;
  try {
    const cfg = await api('/api/map-config' + (S.student ? '?student=' + encodeURIComponent(S.student) : ''));
    return ((cfg.config || {}).amap_key || '').trim();
  } catch (e) {
    return '';
  }
}

async function renderMapPolyline(host, pathsData, purpose) {
  const revision = HISTORY.revision;
  const provider = MAP_SYSTEM.config.provider || 'amap';
  const mapType = MAP_SYSTEM.config.map_type || 'normal';
  host.hidden = false;

  // 切换提供商或重绘时清理旧容器
  if (MAP_SYSTEM.currentProvider[purpose] !== provider) {
    host.innerHTML = '';
    MAP_SYSTEM.instances[purpose] = null;
    if (purpose === 'route') ROUTE.map = null;
    if (purpose === 'history') ROUTE.historyMap = null;
  }
  MAP_SYSTEM.currentProvider[purpose] = provider;

  if (provider === 'amap') {
    const effectiveKey = await getEffectiveAmapKey();
    const AMap = await loadAmap(effectiveKey, MAP_SYSTEM.config.amap_security_code);
    if (purpose === 'history' && revision !== HISTORY.revision) return;
    let map = MAP_SYSTEM.instances[purpose];

    // 配置高德图层与样式
    let amapLayers = [new AMap.TileLayer()];
    let amapStyle = 'amap://styles/normal';
    if (mapType === 'satellite') {
      amapLayers = [new AMap.TileLayer.Satellite()];
    } else if (mapType === 'hybrid') {
      amapLayers = [new AMap.TileLayer.Satellite(), new AMap.TileLayer.RoadNet()];
    } else if (mapType === 'dark') {
      amapStyle = 'amap://styles/dark';
    }

    if (!map) {
      map = new AMap.Map(host, { zoom: 16, viewMode: '2D', resizeEnable: true, layers: amapLayers, mapStyle: amapStyle });
      MAP_SYSTEM.instances[purpose] = map;
      if (purpose === 'route') ROUTE.map = map;
      if (purpose === 'history') ROUTE.historyMap = map;
    } else {
      if (map.setLayers) map.setLayers(amapLayers);
      if (map.setMapStyle) map.setMapStyle(amapStyle);
    }
    map.clearMap();
    const toLngLat = p => [Number(p[0]), Number(p[1])];
    const polylines = pathsData.map(pd => new AMap.Polyline({
      path: pd.coords.map(toLngLat),
      strokeColor: pd.color,
      strokeWeight: pd.weight || 5,
      strokeStyle: pd.dashed ? 'dashed' : 'solid',
      strokeOpacity: pd.opacity !== undefined ? pd.opacity : 0.95
    }));
    map.add(polylines);
    if (polylines.length) map.setFitView(polylines, false, [50, 50, 50, 50]);
    return;
  }

  if (provider === 'baidu') {
    const BMap = await loadBaiduMap(MAP_SYSTEM.config.baidu_ak);
    if (purpose === 'history' && revision !== HISTORY.revision) return;
    host.innerHTML = '';
    const map = new BMap.Map(host);
    map.enableScrollWheelZoom(true);

    let bmapType = window.BMAP_NORMAL_MAP;
    if (mapType === 'satellite' && window.BMAP_SATELLITE_MAP) {
      bmapType = window.BMAP_SATELLITE_MAP;
    } else if (mapType === 'hybrid' && window.BMAP_HYBRID_MAP) {
      bmapType = window.BMAP_HYBRID_MAP;
    }
    if (bmapType && map.setMapType) {
      map.setMapType(bmapType);
    }

    MAP_SYSTEM.instances[purpose] = map;
    if (purpose === 'route') ROUTE.map = map;
    if (purpose === 'history') ROUTE.historyMap = map;
    const allPts = [];
    pathsData.forEach(pd => {
      const bPts = pd.coords.map(p => {
        const [blng, blat] = gcj02ToBd09(Number(p[0]), Number(p[1]));
        return new BMap.Point(blng, blat);
      });
      allPts.push(...bPts);
      const poly = new BMap.Polyline(bPts, {
        strokeColor: pd.color,
        strokeWeight: pd.weight || 5,
        strokeStyle: pd.dashed ? 'dashed' : 'solid',
        strokeOpacity: pd.opacity !== undefined ? pd.opacity : 0.95
      });
      map.addOverlay(poly);
    });
    if (allPts.length) map.setViewport(allPts, { margins: [50, 50, 50, 50] });
    return;
  }

  if (provider === 'tencent') {
    const TMap = await loadTencentMap(MAP_SYSTEM.config.tencent_key);
    if (purpose === 'history' && revision !== HISTORY.revision) return;
    host.innerHTML = '';
    const firstPt = pathsData[0]?.coords[0] || [116.3538, 39.9604];
    const center = new TMap.LatLng(Number(firstPt[1]), Number(firstPt[0]));
    const mapOpts = { center, zoom: 16 };
    if (mapType === 'satellite') {
      mapOpts.mapTypeId = 'satellite';
    } else if (mapType === 'dark') {
      mapOpts.mapStyleId = 'style1';
    }
    const map = new TMap.Map(host, mapOpts);
    MAP_SYSTEM.instances[purpose] = map;
    if (purpose === 'route') ROUTE.map = map;
    if (purpose === 'history') ROUTE.historyMap = map;
    const styles = {};
    const geometries = [];
    const bounds = new TMap.LatLngBounds();
    pathsData.forEach((pd, idx) => {
      const sId = 's_' + idx;
      styles[sId] = new TMap.PolylineStyle({
        color: pd.color,
        width: pd.weight || 5,
        dashArray: pd.dashed ? [8, 6] : undefined
      });
      const tPts = pd.coords.map(p => {
        const pt = new TMap.LatLng(Number(p[1]), Number(p[0]));
        bounds.extend(pt);
        return pt;
      });
      geometries.push({ id: 'pl_' + idx, styleId: sId, paths: tPts });
    });
    new TMap.MultiPolyline({ map, styles, geometries });
    if (!bounds.isEmpty()) map.fitBounds(bounds, { padding: 50 });
    return;
  }

  if (provider === 'osm') {
    const L = await loadLeaflet();
    if (purpose === 'history' && revision !== HISTORY.revision) return;
    if (MAP_SYSTEM.instances[purpose] && MAP_SYSTEM.instances[purpose].remove) {
      MAP_SYSTEM.instances[purpose].remove();
    }
    host.innerHTML = '';
    const firstPt = pathsData[0]?.coords[0] || [116.3538, 39.9604];
    const map = L.map(host).setView([Number(firstPt[1]), Number(firstPt[0])], 16);
    MAP_SYSTEM.instances[purpose] = map;
    if (purpose === 'route') ROUTE.map = map;
    if (purpose === 'history') ROUTE.historyMap = map;

    let tileUrl = (MAP_SYSTEM.config.osm_tile_url || '').trim() || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
    let attribution = '© OpenStreetMap contributors';
    if (mapType === 'satellite') {
      tileUrl = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
      attribution = '© Esri World Imagery';
    } else if (mapType === 'carto_light') {
      tileUrl = 'https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png';
      attribution = '© CartoDB Positron';
    } else if (mapType === 'carto_dark') {
      tileUrl = 'https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png';
      attribution = '© CartoDB Dark Matter';
    } else if (mapType === 'topo') {
      tileUrl = 'https://tile.opentopomap.org/{z}/{x}/{y}.png';
      attribution = '© OpenTopoMap contributors';
    }
    L.tileLayer(tileUrl, { maxZoom: 19, attribution }).addTo(map);

    const grp = L.featureGroup();
    pathsData.forEach(pd => {
      const latlngs = pd.coords.map(p => [Number(p[1]), Number(p[0])]);
      L.polyline(latlngs, {
        color: pd.color,
        weight: pd.weight || 5,
        dashArray: pd.dashed ? '8, 6' : undefined,
        opacity: pd.opacity !== undefined ? pd.opacity : 0.95
      }).addTo(grp);
    });
    grp.addTo(map);
    if (pathsData.some(pd => pd.coords.length)) {
      map.fitBounds(grp.getBounds(), { padding: [50, 50] });
    }
    setTimeout(() => map.invalidateSize(), 150);
    return;
  }

  throw new Error('未知地图提供商: ' + provider);
}

async function drawAmapRoute(ref, send) {
  const host = $('routeMap');
  $('routeCanvas').hidden = true;
  const pathsData = [];
  if (ref && ref.length) pathsData.push({ coords: ref, color: '#7d8798', weight: 4, dashed: true, opacity: 0.9 });
  if (send && send.length) pathsData.push({ coords: send, color: '#2379f6', weight: 5, dashed: false, opacity: 0.95 });
  await renderMapPolyline(host, pathsData, 'route');
}

async function drawAmapHistory(points) {
  const host = $('historyMap');
  $('historyCanvas').hidden = true;
  const path = points.map(p => {
    const pair = String(p.point || '').split(',').map(Number);
    return [pair[0], pair[1]];
  }).filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]));
  if (!path.length) throw new Error('历史记录没有有效轨迹坐标');
  await renderMapPolyline(host, [{ coords: path, color: '#2379f6', weight: 5, dashed: false, opacity: 0.95 }], 'history');
}

function showHistoryCanvas(points) {
  $('historyMap').hidden = true;
  $('historyCanvas').hidden = false;
  const coords = points.map(p => String(p.point || '').split(',').map(Number))
    .filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1]));
  drawRoute([], coords, $('historyCanvas'));
}

function showRouteCanvas() {
  $('routeMap').hidden = true;
  $('routeCanvas').hidden = false;
}

/* -------------------------------- 地图配置面板逻辑 */
function selectMapProvider(provider) {
  MAP_SYSTEM.config.provider = provider;
  ['amap', 'baidu', 'tencent', 'osm'].forEach(p => {
    const card = $('p-card-' + p);
    if (card) card.classList.toggle('active', p === provider);
    const grp = $('param-group-' + p);
    if (grp) grp.hidden = (p !== provider);
  });
  updateMapTypeOptions(provider, MAP_SYSTEM.config.map_type);
}

async function loadMapConfig() {
  try {
    const res = await api('/api/map-config');
    if (res && res.config) {
      Object.assign(MAP_SYSTEM.config, res.config);
    }
  } catch (e) {
    try {
      const local = localStorage.getItem('yun_map_config');
      if (local) Object.assign(MAP_SYSTEM.config, mapPreferences(JSON.parse(local)));
    } catch (_) {}
  }
  const c = MAP_SYSTEM.config;
  cacheMapPreferences(c);
  selectMapProvider(c.provider || 'amap');
  updateMapTypeOptions(c.provider || 'amap', c.map_type || 'normal');
  if ($('cfg_amap_key')) $('cfg_amap_key').value = c.amap_key || '';
  if ($('cfg_amap_security_code')) $('cfg_amap_security_code').value = c.amap_security_code || '';
  if ($('cfg_baidu_ak')) $('cfg_baidu_ak').value = c.baidu_ak || '';
  if ($('cfg_tencent_key')) $('cfg_tencent_key').value = c.tencent_key || '';
  if ($('cfg_osm_tile_url')) $('cfg_osm_tile_url').value = c.osm_tile_url || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
  if ($('cfg_fallback_canvas')) $('cfg_fallback_canvas').checked = c.fallback_canvas !== false;
  if ($('mapcfgStatus')) $('mapcfgStatus').textContent = `已读取地图配置 · 当前提供商：${c.provider || 'amap'} (${c.map_type || 'normal'})`;
}

async function saveMapConfig() {
  const c = {...MAP_SYSTEM.config};
  c.map_type = $('cfg_map_type')?.value || c.map_type || 'normal';
  c.amap_key = ($('cfg_amap_key')?.value || '').trim();
  c.amap_security_code = ($('cfg_amap_security_code')?.value || '').trim();
  c.baidu_ak = ($('cfg_baidu_ak')?.value || '').trim();
  c.tencent_key = ($('cfg_tencent_key')?.value || '').trim();
  c.osm_tile_url = ($('cfg_osm_tile_url')?.value || '').trim() || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
  c.fallback_canvas = $('cfg_fallback_canvas') ? $('cfg_fallback_canvas').checked : true;

  try {
    const res = await api('/api/map-config', { config: c });
    Object.assign(MAP_SYSTEM.config, res.config);
    cacheMapPreferences(res.config);
    if ($('mapcfgStatus')) $('mapcfgStatus').textContent = `保存成功 · 当前地图提供商：${c.provider} · 图层：${c.map_type} · ${new Date().toLocaleTimeString()}`;
    log(`地图配置已更新：选用 ${c.provider} 地图提供商 (图层: ${c.map_type})`);
  } catch (e) {
    if ($('mapcfgStatus')) $('mapcfgStatus').textContent = '保存失败：' + e.message;
  }
}

async function testCurrentMapProvider() {
  const badge = $('mapTestBadge');
  const host = $('mapTestHost');
  if (!badge || !host) return;
  badge.className = 'badge b-warn';
  badge.textContent = '测试加载中...';
  const t0 = performance.now();
  const demoRoute = [
    [116.3532, 39.9610],
    [116.3538, 39.9615],
    [116.3550, 39.9620],
    [116.3565, 39.9618],
    [116.3570, 39.9610],
    [116.3565, 39.9602],
    [116.3550, 39.9600],
    [116.3538, 39.9604],
    [116.3532, 39.9610]
  ];
  MAP_SYSTEM.config.map_type = $('cfg_map_type')?.value || MAP_SYSTEM.config.map_type || 'normal';
  MAP_SYSTEM.config.amap_key = ($('cfg_amap_key')?.value || '').trim();
  MAP_SYSTEM.config.amap_security_code = ($('cfg_amap_security_code')?.value || '').trim();
  MAP_SYSTEM.config.baidu_ak = ($('cfg_baidu_ak')?.value || '').trim();
  MAP_SYSTEM.config.tencent_key = ($('cfg_tencent_key')?.value || '').trim();
  MAP_SYSTEM.config.osm_tile_url = ($('cfg_osm_tile_url')?.value || '').trim() || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';

  try {
    await renderMapPolyline(host, [{ coords: demoRoute, color: '#2563eb', weight: 5, dashed: false, opacity: 0.95 }], 'test');
    const cost = Math.round(performance.now() - t0);
    badge.className = 'badge b-ok';
    badge.textContent = `✅ ${MAP_SYSTEM.config.provider} 渲染成功 (${cost}ms)`;
    log(`地图测试成功：${MAP_SYSTEM.config.provider} 底图与轨迹已正常渲染`);
  } catch (err) {
    badge.className = 'badge b-bad';
    badge.textContent = `❌ 加载失败: ${err.message}`;
    log(`地图测试失败 [${MAP_SYSTEM.config.provider}]: ${err.message}`, 'warn');
  }
}

async function loadRouteMeta() {
  try {
    const j = await api('/api/route-meta');
    ROUTE.meta = j;
    const campus = $('routeCampus');
    const previous = campus.value;
    campus.innerHTML = Object.keys(j.campuses || {}).map(k =>
      `<option value="${k}">${k}</option>`).join('');
    if (previous && j.campuses[previous]) campus.value = previous;
    const src = $('routeSource');
    src.innerHTML = (j.sources || []).map(k => `<option value="${k}">${k}</option>`).join('');
    routeTaskFill();
    routeSchemeChanged();
  } catch (e) { log('读取路线选项失败：' + e.message); }
}

function routeTaskFill() {
  const campus = $('routeCampus').value;
  const tasks = (ROUTE.meta && ROUTE.meta.campuses && ROUTE.meta.campuses[campus]) || [];
  $('routeTask').innerHTML = tasks.map(k => `<option value="${k}">${k}</option>`).join('');
}

function routeSchemeChanged() {
  const deform = $('routeScheme').value === 'deform';
  for (const [ids, hidden] of [[['routeTask', 'routeCampus'], deform],
                              [['routeSource', 'routeSeed', 'routeInterval'], !deform]]) {
    for (const id of ids) {
      const field = $(id);
      field.hidden = hidden;
      field.previousElementSibling.hidden = hidden;
    }
  }
  $('routeHint').textContent = deform
    ? '方案 2 会基于底图生成新的几何轨迹，随机种子相同即可复现。'
    : $('routeTask').value
      ? '方案 1 直接预览所选任务表，执行时会锁定同一张表。'
      : '当前没有任务表，请先添加自己的数据。';
}

async function previewRoute() {
  const scheme = $('routeScheme').value;
  const q = new URLSearchParams({ scheme });
  if (scheme === 'base') {
    q.set('campus', $('routeCampus').value);
    q.set('task', $('routeTask').value);
  } else {
    q.set('src', $('routeSource').value);
    q.set('seed', $('routeSeed').value || '31337');
    q.set('interval', $('routeInterval').value || '2');
  }
  try {
    const d = await api('/api/routes?' + q.toString());
    ROUTE.last = d;
    try { await drawAmapRoute(d.ref || [], d.send || []); }
    catch (mapError) { showRouteCanvas(); drawRoute(d.ref || [], d.send || []); $('routeHint').textContent = `未启用高德地图：${mapError.message}；当前显示离线路线图。`; }
    if (d.error) {
      $('routeMetrics').innerHTML = `<span class="badge b-bad">预览失败</span> ${d.error}`;
      $('routeCommand').textContent = '';
      return;
    }
    const m = d.metrics;
    $('routeMetrics').innerHTML = m
      ? `<div class="metric"><b>总里程</b><span>${m.ref_len_km} km → <strong>${m.send_len_km} km</strong></span></div>
         <div class="metric"><b>配速</b><span>${m.ref_pace ?? '—'} → <strong>${m.send_pace} min/km</strong></span></div>
         <div class="metric"><b>步频</b><span>${m.ref_cadence ?? '—'} → <strong>${m.send_cadence} spm</strong></span></div>
         <div class="metric"><b>采样</b><span>${m.points} 点 · ${m.interval_s}s / 点</span></div>`
      : `<div class="metric"><b>参考路线</b><span>${d.ref_name || '—'}</span></div>
         <div class="metric"><b>发送路线</b><span>${d.send_name || '—'}</span></div>
         <div class="metric"><b>总里程</b><span>${d.send_km ?? '—'} km · ${(d.send || []).length} 点</span></div>`;
    $('routeCommand').textContent = d.command
      ? `python main.py ${d.command.argv.join(' ')} ${d.command.dry.join(' ')}` : '';
    log('已生成路线预览：' + (d.send_name || '当前方案'));
  } catch (e) {
    $('routeMetrics').innerHTML = `<span class="badge b-bad">请求失败</span> ${e.message}`;
  }
}

function drawRoute(ref, send, c = $('routeCanvas')) {
  const ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = '#0b0d13'; ctx.fillRect(0, 0, w, h);
  for (let i = 1; i < 10; i++) {
    ctx.strokeStyle = '#161b27'; ctx.beginPath();
    ctx.moveTo(i * w / 10, 0); ctx.lineTo(i * w / 10, h); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(0, i * h / 10); ctx.lineTo(w, i * h / 10); ctx.stroke();
  }
  const all = ref.concat(send);
  if (!all.length) return;
  const xs = all.map(p => Number(p[0])), ys = all.map(p => Number(p[1]));
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  const pad = 34, dx = Math.max(maxX - minX, 1e-8), dy = Math.max(maxY - minY, 1e-8);
  const point = p => [pad + (Number(p[0]) - minX) / dx * (w - 2 * pad),
                      h - pad - (Number(p[1]) - minY) / dy * (h - 2 * pad)];
  const line = (pts, color, dash, width) => {
    if (!pts.length) return; ctx.save(); ctx.strokeStyle = color; ctx.lineWidth = width;
    ctx.setLineDash(dash || []); ctx.beginPath();
    pts.forEach((p, i) => { const [x, y] = point(p); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke(); ctx.restore();
  };
  line(ref, '#7d8798', [8, 6], 3); line(send, '#4c8dff', [], 4);
  ctx.fillStyle = '#e6e8ee'; ctx.font = '12px Microsoft YaHei'; ctx.fillText('参考路线', 16, 24);
  ctx.fillStyle = '#4c8dff'; ctx.fillText('当前路线', 100, 24);
}

const CONTROL_CONFIG = { revision: 0, student: null, version: null, saving: false };

function resetControlConfig() {
  CONTROL_CONFIG.revision++;
  CONTROL_CONFIG.student = null;
  CONTROL_CONFIG.version = null;
  CONTROL_CONFIG.saving = false;
  $('configSave').disabled = true;
  $('configForm').replaceChildren();
  $('configStatus').textContent = '';
}

function isCurrentControlConfig(student, revision) {
  return student === (S.student || '') && revision === CONTROL_CONFIG.revision;
}

async function loadControlConfig() {
  if (CONTROL_CONFIG.saving) return;
  resetControlConfig();
  const student = S.student || '';
  const revision = CONTROL_CONFIG.revision;
  $('configStatus').textContent = '正在读取配置…';
  try {
    const query = student ? `?student=${encodeURIComponent(student)}` : '';
    const j = await api('/api/control-config' + query);
    if (!isCurrentControlConfig(student, revision)) return;
    const host = $('configForm');
    for (const [sec, kv] of Object.entries(j.config || {})) {
      const box = document.createElement('div'); box.className = 'cfg-section';
      const title = document.createElement('h3'); title.textContent = `[${sec}]`;
      const grid = document.createElement('div'); grid.className = 'cfg-grid';
      box.append(title, grid);
      for (const [key, val] of Object.entries(kv)) {
        if (key.toLowerCase() === 'map_key') continue; // 将项目配置中每个学号的map_key栏移除，但不移除配置文件中的map_key
        const label = document.createElement('label'); label.textContent = key;
        const input = document.createElement('input'); input.dataset.sec = sec; input.dataset.key = key;
        if (val === '__MASKED__' || ['password', 'token', 'privatekey', 'md5key', 'cipherkey', 'cipherkeyencrypted'].includes(key.toLowerCase())) {
          input.type = 'password'; input.autocomplete = 'new-password';
        }
        if (val === '__MASKED__') { input.placeholder = '已隐藏；留空保持原值'; input.dataset.keep = '1'; }
        else input.value = val;
        grid.append(label, input);
      }
      host.appendChild(box);
    }
    CONTROL_CONFIG.student = student;
    CONTROL_CONFIG.version = j.version;
    $('configSave').disabled = false;
    $('configStatus').textContent = `已读取 ${student || '主项目'} · ${new Date().toLocaleTimeString()}`;
  } catch (e) {
    if (isCurrentControlConfig(student, revision)) $('configStatus').textContent = '读取失败：' + e.message;
  }
}

async function saveControlConfig() {
  const { student, revision, saving } = CONTROL_CONFIG;
  if (student === null || saving || !isCurrentControlConfig(student, revision)) return;
  const config = Object.create(null);
  document.querySelectorAll('#configForm input').forEach(input => {
    const sec = input.dataset.sec, key = input.dataset.key;
    config[sec] = config[sec] || Object.create(null);
    config[sec][key] = input.dataset.keep && input.value === '' ? '__KEEP__' : input.value;
  });
  CONTROL_CONFIG.saving = true;
  $('configSave').disabled = true;
  try {
    const result = await api('/api/control-config', { student, config, version: CONTROL_CONFIG.version });
    log(`已保存 ${student || '主项目'} 的 config.ini`);
    if (isCurrentControlConfig(student, revision)) {
      CONTROL_CONFIG.version = result.version;
      document.querySelectorAll('#configForm input').forEach(input => {
        if (input.type === 'password' && input.value && input.value === config[input.dataset.sec]?.[input.dataset.key]) {
          input.value = ''; input.dataset.keep = '1'; input.placeholder = '已隐藏；留空保持原值';
        }
      });
      $('configStatus').textContent = `保存成功 ${student || '主项目'} · ${new Date().toLocaleTimeString()}`;
    }
  } catch (e) {
    if (isCurrentControlConfig(student, revision)) $('configStatus').textContent = '保存失败：' + e.message;
  } finally {
    if (isCurrentControlConfig(student, revision)) {
      CONTROL_CONFIG.saving = false;
      $('configSave').disabled = false;
    }
  }
}

function escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/* ================================================================ 多节点出口管理 */
const ND = { nodes: [], accounts: [], autoFailover: true, editingId: '' };

function nodeProbeBadge(probe) {
  if (!probe) return '<span class="badge b-dim">未检测</span>';
  const st = probe.waf_status || '';
  if (st === 'ok') {
    const ms = probe.latency_ms != null ? ` · ${probe.latency_ms}ms` : '';
    return `<span class="badge b-ok">${escHtml(probe.waf_label || '正常')}${ms}</span>`;
  }
  if (st === 'blocked_405') {
    return `<span class="badge b-err">${escHtml(probe.waf_label || 'WAF 405 拦截')}</span>`;
  }
  if (st === 'unreachable' || st === 'http_error') {
    return `<span class="badge b-warn">${escHtml(probe.waf_label || '不可达')}</span>`;
  }
  return `<span class="badge b-dim">${escHtml(probe.waf_label || '未知')}</span>`;
}

function applyNodesData(j) {
  ND.nodes = Array.isArray(j.nodes) ? j.nodes : [];
  ND.accounts = Array.isArray(j.accounts) ? j.accounts : [];
  ND.autoFailover = Boolean(j.auto_failover_405);
  renderNodes();
}

async function loadNodes() {
  try {
    const j = await api('/api/nodes');
    applyNodesData(j);
    $('nodeStatusMsg').textContent = `已加载 ${ND.nodes.length} 个节点、${ND.accounts.length} 个账号 · ${new Date().toLocaleTimeString()}`;
  } catch (e) {
    $('nodeStatusMsg').textContent = '加载节点信息失败：' + e.message;
    log('加载节点信息失败：' + e.message);
  }
}

function renderNodes() {
  const cb = $('nodeAutoFailover');
  if (cb) cb.checked = ND.autoFailover;

  const enabledCount = ND.nodes.filter(n => n.enabled).length;
  const blockedCount = ND.nodes.filter(n => n.last_probe && n.last_probe.waf_status === 'blocked_405').length;
  const okCount = ND.nodes.filter(n => n.last_probe && n.last_probe.waf_status === 'ok').length;
  $('nodeSummary').innerHTML =
    `<span class="badge b-dim">节点 ${ND.nodes.length}（启用 ${enabledCount}）</span>` +
    (okCount ? `<span class="badge b-ok">健康 ${okCount}</span>` : '') +
    (blockedCount ? `<span class="badge b-err">405 拦截 ${blockedCount}</span>` : '') +
    `<span class="badge b-dim">账号 ${ND.accounts.length}</span>`;

  const cards = $('nodeCards');
  if (!ND.nodes.length) {
    cards.innerHTML = '<div class="hint">暂无节点配置</div>';
  } else {
    cards.innerHTML = ND.nodes.map(n => {
      const p = n.last_probe;
      const ipLine = p && (p.egress_ip || p.egress_region)
        ? `出口：${escHtml(p.egress_ip || '—')}${p.egress_region ? ' · ' + escHtml(p.egress_region) : ''}`
        : (p && p.detail ? `详情：${escHtml(p.detail)}` : '点击“检测”查看出口 IP 与 WAF 连通状态');
      const checkedLine = p && p.checked_at ? `检测于 ${fmtTs(p.checked_at)}` : '';
      return `
      <div class="node-card${n.enabled ? '' : ' is-disabled'}">
        <div class="node-card-head">
          <span class="node-card-title">${escHtml(n.name)}</span>
          <span class="badge ${n.builtin ? 'b-dim' : 'b-ok'}">${n.builtin ? '本机直连' : '代理节点'}</span>
          <span class="badge ${n.enabled ? 'b-ok' : 'b-warn'}">${n.enabled ? '已启用' : '已停用'}</span>
          ${nodeProbeBadge(p)}
        </div>
        <div class="node-card-meta">
          <div class="mono">ID: ${escHtml(n.id)}　地址: ${escHtml(n.proxy_display || n.proxy)}</div>
          <div>${ipLine}</div>
          <div>已分配 <b>${n.account_count || 0}</b> 个账号 · <b>${n.schedule_count || 0}</b> 个启用定时${n.note ? ' · ' + escHtml(n.note) : ''}</div>
          ${checkedLine ? `<div class="hint">${checkedLine}</div>` : ''}
        </div>
        <div class="node-card-actions">
          <button type="button" class="btn-xs primary" onclick="probeNodes('${escHtml(n.id)}')">检测</button>
          <button type="button" class="btn-xs" onclick="openNodeDialog('${escHtml(n.id)}')">编辑</button>
          <button type="button" class="btn-xs" onclick="toggleNode('${escHtml(n.id)}', ${n.enabled ? 'false' : 'true'})">${n.enabled ? '停用' : '启用'}</button>
          ${n.builtin ? '' : `<button type="button" class="btn-xs danger" onclick="deleteNode('${escHtml(n.id)}')">删除</button>`}
        </div>
      </div>`;
    }).join('');
  }

  // 批量迁移下拉框
  const fromSel = $('nodeMigrateFrom'), toSel = $('nodeMigrateTo');
  if (fromSel && toSel) {
    const prevFrom = fromSel.value || '*';
    const prevTo = toSel.value || '';
    fromSel.innerHTML = '<option value="*">全部账号</option>' +
      ND.nodes.map(n => `<option value="${escHtml(n.id)}">${escHtml(n.name)}（${n.account_count || 0}）</option>`).join('');
    toSel.innerHTML = ND.nodes.map(n => `<option value="${escHtml(n.id)}">${escHtml(n.name)}${n.enabled ? '' : '（已停用）'}</option>`).join('');
    if ([...fromSel.options].some(o => o.value === prevFrom)) fromSel.value = prevFrom;
    if ([...toSel.options].some(o => o.value === prevTo)) toSel.value = prevTo;
  }

  // 账号分配表
  const tbody = $('nodeAccountRows');
  if (!ND.accounts.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="hint" style="text-align:center;padding:16px">未发现账号项目</td></tr>';
  } else {
    tbody.innerHTML = ND.accounts.map(acc => {
      const stu = acc.student || acc.name || '';
      const optsHtml = ND.nodes.map(n =>
        `<option value="${escHtml(n.id)}"${acc.node_id === n.id ? ' selected' : ''}>${escHtml(n.name)}${n.enabled ? '' : '（已停用）'}</option>`
      ).join('') + (acc.node_id === '__custom__'
        ? `<option value="__custom__" selected>${escHtml(acc.node_name)}</option>` : '');
      const probe = (ND.nodes.find(n => n.id === acc.node_id) || {}).last_probe;
      const curBadge = acc.node_enabled === false
        ? `<span class="badge b-warn">${escHtml(acc.node_name)}（停用）</span>`
        : (probe && probe.waf_status === 'blocked_405'
          ? `<span class="badge b-err">${escHtml(acc.node_name)}（405）</span>`
          : `<span class="badge b-ok">${escHtml(acc.node_name)}</span>`);
      return `
      <tr>
        <td class="mono"><b>${escHtml(stu)}</b></td>
        <td>${escHtml(acc.school || '—')}</td>
        <td>${acc.token ? '<span class="badge b-ok">有 token</span>' : '<span class="badge b-warn">空</span>'}</td>
        <td>${acc.schedule_count || 0} 个</td>
        <td>${curBadge}</td>
        <td>
          <select aria-label="选择 ${escHtml(stu)} 的运行节点" onchange="assignAccountNode('${escHtml(stu)}', this.value)">
            ${optsHtml}
          </select>
        </td>
      </tr>`;
    }).join('');
  }
}

function openNodeDialog(id = '') {
  ND.editingId = id || '';
  const n = id ? ND.nodes.find(x => x.id === id) : null;
  $('nodeDlgTitle').textContent = n ? `编辑节点：${n.name}` : '新增代理节点';
  $('ndId').value = n ? n.id : '';
  $('ndId').disabled = Boolean(n);
  $('ndName').value = n ? n.name : '';
  $('ndProxy').value = n ? (n.builtin ? 'direct' : n.proxy) : '';
  $('ndProxy').disabled = Boolean(n && n.builtin);
  $('ndNote').value = n ? (n.note || '') : '';
  $('ndEnabled').checked = n ? Boolean(n.enabled) : true;
  $('ndErr').textContent = '';
  $('nodeDlg').showModal();
}

async function saveNodeDialog() {
  $('ndErr').textContent = '';
  const payload = {
    id: $('ndId').value.trim(),
    name: $('ndName').value.trim(),
    proxy: $('ndProxy').value.trim(),
    note: $('ndNote').value.trim(),
    enabled: $('ndEnabled').checked,
  };
  try {
    const j = await api('/api/nodes', { action: 'save_node', node: payload });
    applyNodesData(j);
    $('nodeDlg').close();
    const msg = `已保存节点「${j.node.name}」` + (j.synced_accounts ? `，同步更新了 ${j.synced_accounts} 个账号` : '');
    $('nodeStatusMsg').textContent = msg;
    log('🌐 ' + msg);
  } catch (e) {
    $('ndErr').textContent = e.message;
  }
}

async function deleteNode(id) {
  const n = ND.nodes.find(x => x.id === id);
  if (!confirm(`确定删除节点「${n ? n.name : id}」？\n绑定到该节点的账号将自动回退至本机直连。`)) return;
  try {
    const j = await api('/api/nodes', { action: 'delete_node', id });
    applyNodesData(j);
    const msg = `已删除节点 ${id}` + (j.reset_accounts ? `（${j.reset_accounts} 个账号已回退至本机直连）` : '');
    $('nodeStatusMsg').textContent = msg;
    log('🗑 ' + msg);
  } catch (e) { alert('删除失败：' + e.message); }
}

async function toggleNode(id, enabled) {
  try {
    const j = await api('/api/nodes', { action: 'toggle_node', id, enabled });
    applyNodesData(j);
    const msg = `节点「${j.node.name}」已${enabled ? '启用' : '停用'}`;
    $('nodeStatusMsg').textContent = msg;
    log('🌐 ' + msg);
  } catch (e) { alert('切换状态失败：' + e.message); }
}

async function saveNodeSettings() {
  const auto = $('nodeAutoFailover').checked;
  try {
    const j = await api('/api/nodes', { action: 'set_settings', auto_failover_405: auto });
    applyNodesData(j);
    const msg = `已${auto ? '开启' : '关闭'}「遇到 HTTP 405 自动故障切换」`;
    $('nodeStatusMsg').textContent = msg;
    log('🛡️ ' + msg);
  } catch (e) { alert('保存策略失败：' + e.message); }
}

async function probeNodes(id = '*') {
  $('nodeStatusMsg').textContent = id === '*' ? '正在并发检测所有节点出口 IP 与 WAF 状态…' : `正在检测节点 ${id}…`;
  try {
    const j = await api('/api/nodes', { action: 'probe', id });
    applyNodesData(j);
    const entries = Object.values(j.probes || {});
    const summary = entries.map(p => `${p.node_id}: ${p.waf_label}`).join('；');
    $('nodeStatusMsg').textContent = `检测完成（${new Date().toLocaleTimeString()}）：${summary}`;
    log('🔎 节点检测：' + summary);
  } catch (e) {
    $('nodeStatusMsg').textContent = '检测失败：' + e.message;
    log('节点检测失败：' + e.message);
  }
}

async function assignAccountNode(student, nodeId) {
  if (!nodeId || nodeId === '__custom__') return;
  const acc = ND.accounts.find(a => (a.student || a.name) === student);
  try {
    const j = await api('/api/nodes', {
      action: 'assign',
      student,
      config: acc ? acc.config : '',
      node_id: nodeId,
    });
    applyNodesData(j);
    const msg = `账号 ${student} 已切换至节点「${j.node.name}」（立即生效）`;
    $('nodeStatusMsg').textContent = msg;
    log('🔀 ' + msg);
  } catch (e) {
    alert('分配节点失败：' + e.message);
    await loadNodes();
  }
}

async function balanceAccountNodes(healthyOnly) {
  const label = healthyOnly ? '仅健康且已启用的节点' : '所有已启用的节点';
  if (!confirm(`确定按定时任务负载，将全部账号一键均衡分配到${label}？`)) return;
  try {
    const j = await api('/api/nodes', { action: 'balance', healthy_only: Boolean(healthyOnly) });
    applyNodesData(j);
    const dist = (j.targets || []).map(n => `${n.name}: ${j.distribution[n.id] || 0}`).join('，');
    const msg = `均衡分配完成（变更 ${j.changed}/${j.total} 个账号）：${dist}`;
    $('nodeStatusMsg').textContent = msg;
    log('⚖️ ' + msg);
  } catch (e) { alert('均衡分配失败：' + e.message); }
}

async function migrateAccountNodes() {
  const fromId = $('nodeMigrateFrom').value;
  const toId = $('nodeMigrateTo').value;
  if (!toId) { alert('请选择目标节点'); return; }
  if (fromId === toId) { alert('来源节点与目标节点相同'); return; }
  const fromName = fromId === '*' ? '全部账号' : ((ND.nodes.find(n => n.id === fromId) || {}).name || fromId);
  const toName = (ND.nodes.find(n => n.id === toId) || {}).name || toId;
  if (!confirm(`确定将「${fromName}」下的账号全部迁移到「${toName}」？`)) return;
  try {
    const j = await api('/api/nodes', { action: 'migrate', from_node_id: fromId, to_node_id: toId });
    applyNodesData(j);
    const msg = `已迁移 ${j.migrated} 个账号至「${j.to_node.name}」`;
    $('nodeStatusMsg').textContent = msg;
    log('🚚 ' + msg);
  } catch (e) { alert('迁移失败：' + e.message); }
}

boot();
