'use strict';
// Open files, automatic draft saving, find and replace.

const Editor = (() => {
  const MODES = {
    py: 'python', js: 'javascript', json: 'application/json', css: 'css', html: 'htmlmixed', svg: 'xml', xml: 'xml',
    sh: 'shell', md: 'markdown', c: 'text/x-csrc', cpp: 'text/x-c++src', h: 'text/x-c++src',
  };
  const open = new Map(); // path -> { path, doc, live, rev, saved, saving, timer, status, locked, conflict, isNew }
  const hasKeyboard = matchMedia('(hover: hover)').matches;
  let active = null;
  let onDraftChange = () => {};

  const cm = CodeMirror($('code'), {
    lineNumbers: true, matchBrackets: true, autoCloseBrackets: true, styleActiveLine: true, lineWrapping: true,
    indentUnit: 4, inputStyle: 'contenteditable', screenReaderLabel: 'เนื้อหาไฟล์ กด Esc เพื่อออกจากช่องแก้ไข',
    extraKeys: {
      Tab: (e) => (e.somethingSelected() ? e.indentSelection('add') : e.execCommand('insertSoftTab')),
      'Shift-Tab': 'indentLess',
      Esc: () => ($('findBar').hidden ? leave() : closeFind()),
      'Ctrl-F': () => openFind(), 'Cmd-F': () => openFind(),
      'Ctrl-S': () => saveNow(), 'Cmd-S': () => saveNow(),
    },
  });

  // Tab indents inside the editor, so Esc must land after it: otherwise the keyboard could never get past.
  const leave = () => ($('mainButton').disabled ? $('searchInput') : $('mainButton')).focus();

  const isChanged = (file) => file.isNew || file.doc.getValue() !== file.live;

  function draw() {
    $('tabs').replaceChildren(...[...open.values()].map((file) => el('span', { class: `tab${file === active ? ' active' : ''}` },
      el('button', { type: 'button', class: 'tab-name', title: file.path, 'aria-current': String(file === active), onclick: () => activate(file) },
        fileName(file.path), isChanged(file) ? el('span', { class: 'dot', title: 'แก้ค้างไว้', 'aria-label': 'แก้ค้างไว้' }) : ''),
      el('button', { type: 'button', class: 'tab-close', 'aria-label': `ปิด ${fileName(file.path)}`, onclick: guarded(() => close(file)) }, icon('close')))));
    $('filebar').hidden = $('code').hidden = !active;
    $('welcome').hidden = Boolean(active);
    if (!active) { closeFind(); $('fileNote').hidden = true; return; }
    $('fileName').textContent = active.path;
    $('saved').textContent = active.locked ? 'ดูได้อย่างเดียว' : active.status || (hasKeyboard ? 'กด Esc เพื่อออกจากช่องแก้ไข' : '');
    $('saved').classList.toggle('unsaved', active.status.includes('ยังไม่ได้บันทึก'));
    $('discardButton').disabled = active.locked || !isChanged(active);
    $('undoButton').disabled = active.locked;
    $('redoButton').disabled = active.locked;
    drawNote();
  }

  function drawNote() {
    const note = $('fileNote');
    note.hidden = !(active.locked || active.conflict);
    if (active.locked) {
      $('fileNoteText').textContent = active.locked;
      $('fileNoteActions').replaceChildren();
    } else if (active.conflict) {
      $('fileNoteText').textContent = 'ไฟล์นี้ในเครื่องถูกเปลี่ยนจากที่อื่นหลังจากเริ่มแก้ ถ้าใช้ของฉัน ส่วนที่ถูกเปลี่ยนนั้นจะหายไป';
      const choose = (path) => guarded(async () => {
        await api(path, 'POST', { path: active.path });
        await reload(active);
      });
      $('fileNoteActions').replaceChildren(
        el('button', { type: 'button', class: 'btn', onclick: () => Flow.showDraftDiff() }, 'ดูความต่าง'),
        el('button', { type: 'button', class: 'btn', onclick: choose('draft/discard') }, 'ใช้ของในเครื่อง'),
        el('button', { type: 'button', class: 'btn', onclick: choose('draft/keep-mine') }, 'ใช้ของฉัน'));
    }
  }

  function activate(file) {
    active = file;
    cm.swapDoc(file.doc);
    cm.setOption('readOnly', Boolean(file.locked));
    draw();
    cm.refresh();
  }

  async function fetchFile(path) {
    const data = await api(`file?path=${encodeURIComponent(path)}`);
    return { ...data, locked: data.locked ? Flow.state().python_locked : '' };
  }

  async function show(path, line = 0) {
    let file = open.get(path);
    if (!file) {
      const data = await fetchFile(path);
      file = open.get(path);
      if (!file) {
        const doc = CodeMirror.Doc(data.text, MODES[path.split('.').pop()] || 'text/plain');
        file = {
          path, doc, live: data.live, rev: data.rev, saved: data.text, saving: null, timer: 0,
          status: data.rev ? 'บันทึกร่างแล้ว' : '', locked: data.locked, conflict: data.conflict, isNew: data.is_new,
        };
        open.set(path, file);
        doc.on('change', () => changed(file));
      }
    }
    activate(file);
    if (line) goTo(line);
    return file;
  }

  function goTo(line) {
    const at = Math.max(0, line - 1);
    cm.setCursor({ line: at, ch: 0 });
    cm.scrollIntoView({ line: at, ch: 0 }, 160);
    cm.addLineClass(at, 'background', 'found-line');
    setTimeout(() => cm.removeLineClass(at, 'background', 'found-line'), 4000);
    cm.focus();
  }

  function changed(file) {
    if (file.loading) return;
    file.status = 'กำลังบันทึกร่าง...';
    clearTimeout(file.timer);
    file.timer = setTimeout(() => save(file).catch(() => {}), 700);
    onDraftChange();
    draw();
  }

  // One request per file at a time. Text typed while a request runs is saved by the next round.
  function save(file) {
    clearTimeout(file.timer);
    file.saving = file.saving || saveLoop(file).finally(() => { file.saving = null; });
    return file.saving;
  }

  async function saveLoop(file) {
    while (open.has(file.path) && file.doc.getValue() !== file.saved) {
      const text = file.doc.getValue();
      try {
        const done = await api('draft', 'PUT', { path: file.path, text, rev: file.rev });
        file.rev = done.rev;
        file.saved = text;
        file.isNew = file.isNew && Boolean(done.rev);
        file.status = done.rev ? 'บันทึกร่างแล้ว' : 'เหมือนของที่ใช้อยู่';
        await Files.refresh();
      } catch (error) {
        if (error.status !== 0) {
          file.status = `ยังไม่ได้บันทึก: ${error.message}`;
          draw();
          if (error.status === 409) await offerReload(file, error.message);
          throw error;
        }
        file.status = 'ติดต่อเครื่องไม่ได้ ยังไม่ได้บันทึก กำลังลองใหม่ อย่าเพิ่งปิดหน้านี้';
        draw();
        await wait(3000);
      }
      draw();
    }
  }

  async function offerReload(file, message) {
    if (await ask('บันทึกร่างไม่ได้', `${message} ถ้าโหลดใหม่ ข้อความที่เพิ่งพิมพ์ในหน้าต่างนี้จะหายไป`, 'โหลดไฟล์ใหม่')) await reload(file);
  }

  const saveAll = () => Promise.all([...open.values()].filter((f) => !f.locked).map(save));
  async function saveNow() {
    if (!active || active.locked) return;
    await save(active);
    toast('บันทึกร่างแล้ว ของที่ใช้งานอยู่ยังไม่เปลี่ยน');
  }

  async function reload(file) {
    clearTimeout(file.timer);
    let data;
    try {
      data = await fetchFile(file.path);
    } catch (error) {
      if (error.status !== 404) throw error;
      forget(file); // a new file that was discarded
      await Files.refresh();
      return;
    }
    const place = file.doc.getCursor();
    file.loading = true;
    if (file.doc.getValue() !== data.text) file.doc.setValue(data.text);
    file.doc.setCursor(place);
    file.loading = false;
    Object.assign(file, { live: data.live, rev: data.rev, saved: data.text, conflict: data.conflict, isNew: data.is_new, locked: data.locked });
    file.status = data.rev ? 'บันทึกร่างแล้ว' : '';
    await Files.refresh();
    onDraftChange();
    draw();
  }

  // The files stay open in their tabs.
  async function home() {
    if (active && !active.locked) await save(active);
    active = null;
    draw();
  }

  async function reloadPath(path) {
    if (open.has(path)) await reload(open.get(path));
  }

  async function reloadAll() {
    for (const file of [...open.values()]) await reload(file);
  }

  function forget(file) {
    open.delete(file.path);
    if (active !== file) return draw();
    const next = [...open.values()].pop();
    if (next) return activate(next);
    active = null;
    return draw();
  }

  async function close(file) {
    if (!file.locked) await save(file);
    forget(file);
  }

  async function discard() {
    const file = active;
    if (!await ask('ทิ้งที่แก้ในไฟล์นี้', `${fileName(file.path)} จะกลับไปเหมือนของที่ใช้งานอยู่`, 'ทิ้งที่แก้')) return;
    clearTimeout(file.timer);
    if (file.saving) await file.saving.catch(() => {});
    await api('draft/discard', 'POST', { path: file.path });
    await reload(file);
  }

  // ---- find and replace in the open file ----

  const finder = (from) => cm.getSearchCursor($('findInput').value, from, { caseFold: true });

  function openFind() {
    if (!active) return;
    $('findBar').hidden = false;
    $('replaceInput').disabled = $('replaceButton').disabled = $('replaceAllButton').disabled = Boolean(active.locked);
    if (cm.somethingSelected() && !cm.getSelection().includes('\n')) $('findInput').value = cm.getSelection();
    $('findInput').focus();
    $('findInput').select();
    count();
  }

  function closeFind() {
    if ($('findBar').hidden) return;
    $('findBar').hidden = true;
    if (active) cm.focus();
  }

  function count() {
    let total = 0;
    if ($('findInput').value) for (const cursor = finder(CodeMirror.Pos(0, 0)); cursor.findNext();) total += 1;
    $('findCount').textContent = $('findInput').value ? (total ? `พบ ${total} แห่ง` : 'ไม่พบ') : '';
    return total;
  }

  function findNext() {
    if (!count()) return false;
    let cursor = finder(cm.getCursor('to'));
    if (!cursor.findNext()) (cursor = finder(CodeMirror.Pos(0, 0))).findNext();
    cm.setSelection(cursor.from(), cursor.to());
    cm.scrollIntoView({ from: cursor.from(), to: cursor.to() }, 120);
    return true;
  }

  function replaceOne() {
    const selected = cm.getSelection().toLowerCase();
    if (selected && selected === $('findInput').value.toLowerCase()) cm.replaceSelection($('replaceInput').value);
    findNext();
  }

  function replaceAll() {
    let total = 0;
    if (!$('findInput').value) return;
    cm.operation(() => {
      for (const cursor = finder(CodeMirror.Pos(0, 0)); cursor.findNext(); total += 1) cursor.replace($('replaceInput').value);
    });
    count();
    toast(`แทนที่แล้ว ${total} แห่ง กดเลิกทำเพื่อย้อนได้`);
  }

  $('findBar').addEventListener('submit', (event) => { event.preventDefault(); findNext(); });
  $('findBar').addEventListener('keydown', (event) => { if (event.key === 'Escape') closeFind(); });
  $('findInput').addEventListener('input', count);
  $('replaceButton').addEventListener('click', replaceOne);
  $('replaceAllButton').addEventListener('click', replaceAll);
  $('findClose').addEventListener('click', closeFind);
  $('findButton').addEventListener('click', openFind);
  $('undoButton').addEventListener('click', () => cm.undo());
  $('redoButton').addEventListener('click', () => cm.redo());
  $('discardButton').addEventListener('click', guarded(discard));
  window.addEventListener('beforeunload', (event) => {
    if ([...open.values()].some((f) => !f.locked && f.doc.getValue() !== f.saved)) event.preventDefault();
  });

  return {
    show, home, saveAll, reloadAll, reloadPath, draftChanged: () => onDraftChange(), refresh: () => cm.refresh(),
    activePath: () => (active ? active.path : ''),
    onDraftChange: (handler) => { onDraftChange = handler; },
  };
})();
