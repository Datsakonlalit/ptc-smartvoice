'use strict';
// File list, search, new file.

const Files = (() => {
  let files = [];
  let drafts = [];
  const expanded = new Set(['ไฟล์ที่ลงใน ESP32']);
  let searchTimer = 0;
  let searchNumber = 0;

  async function refresh() {
    const data = await api('files');
    files = data.files;
    drafts = data.drafts;
    drawList();
    Flow.draw();
  }

  const open = (path, line) => guarded(async () => {
    await Editor.show(path, line);
    document.body.classList.remove('show-files');
    Editor.refresh();
    drawList();
  });

  const homeButton = (view, symbol, name) => el('button', {
    type: 'button', class: 'group home', 'data-view': view, 'aria-current': String(!Editor.activePath() && Home.view() === view), onclick: goHome(view),
  }, icon(symbol), name);

  const goHome = (view) => guarded(async () => {
    await Editor.home();
    Home.show(view);
    document.body.classList.remove('show-files');
    drawList();
    document.querySelector(`.home[data-view=${view}]`)?.focus();
    await Home.refresh();
  });

  function fileButton(path, extra = '') {
    const info = files.find((f) => f.path === path) || { label: '', locked: false };
    const draft = drafts.find((d) => d.path === path);
    const state = draft ? (draft.conflict ? 'ชนกับของใหม่' : 'แก้ค้างไว้') : info.locked ? 'ดูอย่างเดียว' : '';
    return el('button', { type: 'button', class: 'file', title: path, 'aria-current': String(path === Editor.activePath()), onclick: open(path) },
      el('span', { class: 'file-title' }, info.label || fileName(path)),
      el('span', { class: 'file-path' }, extra || (info.label ? fileName(path) : '')),
      state ? el('span', { class: `tag${draft ? ' draft' : ''}` }, state) : '');
  }

  function drawGroups() {
    const parts = [homeButton('values', 'tune', 'ค่าสำคัญ'), homeButton('flow', 'flow', 'ภาพการทำงาน')];
    if (drafts.length) parts.push(section('แก้ค้างไว้', drafts.map((d) => fileButton(d.path, d.path))));
    const groups = new Map();
    for (const file of files) groups.set(file.group, [...(groups.get(file.group) || []), file]);
    for (const [name, members] of groups) {
      const isOpen = expanded.has(name);
      const list = el('div', { class: 'group-files', hidden: !isOpen }, ...members.map((f) => fileButton(f.path)));
      const toggle = el('button', {
        type: 'button', class: 'group', 'aria-expanded': String(isOpen),
        onclick: () => {
          expanded[isOpen ? 'delete' : 'add'](name);
          drawGroups();
          [...document.querySelectorAll('.group')].find((b) => b.dataset.name === name).focus();
        },
      }, icon('chevron'), el('span', {}, name), el('span', { class: 'group-count' }, String(members.length)));
      toggle.dataset.name = name;
      parts.push(el('div', {}, toggle, list));
    }
    $('fileList').replaceChildren(...parts);
  }

  const section = (title, items) => el('div', { class: 'section' }, el('h2', {}, title), ...items);

  // Draws the last search again as well, so that the marks of changed files stay right.
  let hits = [];
  let note = '';

  function drawSearch() {
    const low = $('searchInput').value.trim().toLowerCase();
    const named = files.filter((f) => `${f.path} ${f.label} ${f.group}`.toLowerCase().includes(low)).slice(0, 30);
    const parts = named.length ? [section('ชื่อไฟล์ตรงกัน', named.map((f) => fileButton(f.path)))] : [];
    const rows = hits.map((hit) => el('button', { type: 'button', class: 'file', onclick: open(hit.path, hit.line) },
      el('span', { class: 'hit' }, hit.text),
      el('span', { class: 'file-path' }, `${(files.find((f) => f.path === hit.path) || {}).label || fileName(hit.path)} บรรทัด ${hit.line}`)));
    if (rows.length) parts.push(section(hits.length >= 200 ? 'ในไฟล์ (แสดง 200 แห่งแรก)' : `ในไฟล์ ${hits.length} แห่ง`, rows));
    if (note) parts.push(el('p', { class: 'list-note', role: 'status' }, note));
    else if (!parts.length) parts.push(el('p', { class: 'list-note', role: 'status' }, 'ไม่พบคำนี้ ลองคำที่สั้นลง'));
    $('fileList').replaceChildren(...parts);
  }

  const drawList = () => ($('searchInput').value.trim() ? drawSearch() : drawGroups());

  async function search() {
    const query = $('searchInput').value.trim();
    searchNumber += 1;
    const mine = searchNumber;
    hits = [];
    note = query.length < 2 ? 'พิมพ์อย่างน้อย 2 ตัวอักษรเพื่อค้นหาในไฟล์' : 'กำลังค้นหาในไฟล์...';
    drawList();
    if (query.length < 2) return;
    let found = [];
    let message = '';
    try {
      found = (await api(`search?q=${encodeURIComponent(query)}`)).hits;
    } catch (error) {
      message = error.message;
    }
    if (mine !== searchNumber) return;
    hits = found;
    note = message;
    drawList();
  }

  function openNewFile() {
    const folders = [...new Set(files.map((f) => f.path.slice(0, f.path.lastIndexOf('/'))))];
    $('newFileFolder').replaceChildren(...folders.map((f) => el('option', { value: f }, f)));
    $('newFileName').value = '';
    $('newFileError').textContent = '';
    $('newFile').showModal();
    $('newFileName').focus();
  }

  async function createFile(event) {
    event.preventDefault();
    const path = `${$('newFileFolder').value}/${$('newFileName').value.trim()}`;
    const problem = files.some((f) => f.path === path) || drafts.some((d) => d.path === path) ? 'มีไฟล์ชื่อนี้อยู่แล้ว' : '';
    try {
      if (problem) throw new ApiError(problem, 409);
      await api('draft', 'PUT', { path, text: '', rev: '' });
      $('newFile').close();
      await refresh();
      await open(path)();
    } catch (error) {
      $('newFileError').textContent = error.message;
      $('newFileName').focus();
    }
  }

  $('searchInput').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(search, 350); });
  $('searchInput').addEventListener('keydown', (event) => { if (event.key === 'Enter') { clearTimeout(searchTimer); search(); } });
  $('newFileButton').addEventListener('click', openNewFile);
  $('newFileForm').addEventListener('submit', createFile);
  $('filesOpen').addEventListener('click', () => { document.body.classList.add('show-files'); $('searchInput').focus(); });
  $('filesClose').addEventListener('click', () => { document.body.classList.remove('show-files'); $('filesOpen').focus(); });

  return {
    refresh, open, goHome, drafts: () => drafts,
    has: (path) => files.some((f) => f.path === path),
    title: (path) => (files.find((f) => f.path === path) || {}).label || fileName(path),
  };
})();
