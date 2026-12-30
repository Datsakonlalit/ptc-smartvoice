'use strict';
// Check -> review -> publish, the wait after a restart, and the history.

const Flow = (() => {
  let state = {};
  let fingerprint = ''; // set while the last check is good for the current drafts
  let checking = false;

  function draw() {
    const count = Files.drafts().length;
    const at = fingerprint ? 2 : checking ? 1 : 0;
    [...$('steps').children].forEach((step, i) => {
      step.className = i < at ? 'done' : i === at ? 'now' : '';
      if (i === at) step.setAttribute('aria-current', 'step'); else step.removeAttribute('aria-current');
    });
    $('draftCount').textContent = count ? `แก้ค้างไว้ ${count} ไฟล์` : 'ยังไม่ได้แก้อะไร';
    const button = $('mainButton');
    button.disabled = checking || !count;
    button.textContent = checking ? 'กำลังตรวจ...' : fingerprint ? 'ดูและใช้งานจริง' : 'ตรวจ';
  }

  function forgetCheck() {
    fingerprint = '';
    $('result').hidden = true;
    draw();
  }

  function showResult(kind, title, items = []) {
    const rows = items.map((item) => {
      const place = [item.path && fileName(item.path), item.line && `บรรทัด ${item.line}`].filter(Boolean).join(' ');
      const text = [el('b', {}, place ? `${place}: ` : ''), item.message, item.detail ? el('code', {}, item.detail) : ''];
      return el('li', {}, item.path ? el('button', { type: 'button', onclick: Files.open(item.path, item.line) }, ...text) : el('p', {}, ...text));
    });
    $('result').className = `result ${kind}`;
    $('result').replaceChildren(el('div', { class: 'result-title' }, icon(kind === 'good' ? 'ok' : 'warn'), el('h2', {}, title),
      el('button', { type: 'button', class: 'btn quiet icon', 'aria-label': 'ปิดผลตรวจ', onclick: () => { $('result').hidden = true; } }, icon('close'))), el('ul', {}, ...rows));
    $('result').hidden = false;
  }

  // ---- check ----

  // The browser itself reads the changed JavaScript, which finds more than the bracket check on the server.
  function parseScript(text) {
    const id = Math.random();
    return new Promise((done) => {
      const finish = (answer) => { clearTimeout(timer); removeEventListener('message', listen); done(answer); };
      const listen = (event) => { if (event.source === $('parser').contentWindow && event.data.id === id) finish(event.data); };
      const timer = setTimeout(() => finish(null), 5000);
      addEventListener('message', listen);
      $('parser').contentWindow.postMessage({ id, text }, '*');
    });
  }

  async function scriptProblems() {
    const found = [];
    for (const { path } of Files.drafts().filter((d) => d.path.endsWith('.js'))) {
      const { text } = await api(`file?path=${encodeURIComponent(path)}`);
      const answer = await parseScript(text);
      if (answer && answer.message) found.push({ path, line: answer.line, message: 'JavaScript เขียนผิดรูปแบบ', detail: answer.message.replace(/^Uncaught |Failed to execute 'append' on 'Element': /g, '') });
    }
    return found;
  }

  async function followJob(id) {
    for (;;) {
      const { job } = await api('state', 'GET', null, { timeout: 20000 });
      if (job.id !== id) throw new ApiError('ผลตรวจหายไป กรุณาตรวจอีกครั้ง', 409);
      if (!job.running) return job;
      await wait(700);
    }
  }

  async function check() {
    checking = true;
    $('result').hidden = true;
    draw();
    try {
      await Editor.saveAll();
      const { job: id } = await api('check', 'POST');
      const job = await followJob(id);
      if (job.error) throw new ApiError(job.error, 500);
      const problems = job.problems.length ? job.problems : await scriptProblems();
      if (problems.length) {
        showResult('bad', `ยังใช้ไม่ได้ ต้องแก้ ${problems.length} จุด`, problems);
        const first = $('result').querySelector('li button');
        if (first) first.focus();
      } else if (job.outdated) {
        showResult('bad', 'มีการแก้ระหว่างตรวจ กรุณากดตรวจอีกครั้ง');
      } else {
        fingerprint = job.fingerprint;
        showResult('good', 'ตรวจแล้ว ใช้ได้');
      }
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      showResult('bad', error.message);
    } finally {
      checking = false;
      draw();
      if (fingerprint) $('mainButton').focus();
    }
  }

  // ---- review and publish ----

  function diffView(files) {
    return files.map((file) => el('section', { class: 'diff' },
      el('h3', {}, el('span', {}, file.path), el('small', {}, `${file.status === 'new' ? 'ไฟล์ใหม่ ' : file.status === 'removed' ? 'ลบไฟล์ ' : ''}เพิ่ม ${file.added} ลบ ${file.removed} บรรทัด`)),
      el('div', { class: 'diff-rows' }, ...file.rows.map((row) => el('div', { class: `row ${row.kind}` },
        el('span', { class: 'num' }, String(row.new || row.old || '')),
        el('span', { class: 'sign', 'aria-label': row.kind === 'add' ? 'เพิ่ม' : row.kind === 'del' ? 'ลบ' : '' }, row.kind === 'add' ? '+' : row.kind === 'del' ? '-' : ''),
        el('span', { class: 'text' }, row.text))))));
  }

  async function openReview(canPublish) {
    await Editor.saveAll();
    const [diff, now] = await Promise.all([api('diff'), api('state')]);
    state = now;
    $('reviewDiff').replaceChildren(...diffView(diff.files));
    $('publishForm').hidden = !canPublish;
    $('noteError').textContent = '';
    const effect = diff.restart ? 'โปรแกรมจะปิดแล้วเปิดใหม่ ใช้เวลาประมาณ 1 นาที ถ้าเปิดไม่ขึ้น ระบบใส่ของเดิมกลับให้เอง'
      : state.mode === 'pc' ? 'บันทึกลงโปรแกรมในคอมเครื่องนี้ ถ้าจะใช้จริงต้องส่งขึ้น Pi หรือลงบอร์ด ESP32 ต่อ' : 'มีผลทันที ไม่ต้องเปิดโปรแกรมใหม่';
    $('reviewInfo').textContent = effect;
    if (diff.restart && state.busy) $('noteError').textContent = `ตอนนี้ยังใช้งานจริงไม่ได้: ${state.busy}`;
    $('review').showModal();
    if (canPublish) $('noteInput').focus();
  }

  async function publish(event) {
    event.preventDefault();
    const note = $('noteInput').value.trim();
    if (!note) {
      $('noteError').textContent = 'เขียนสั้น ๆ ก่อนว่าแก้อะไร จะได้หาเจอในประวัติ';
      $('noteInput').focus();
      return;
    }
    $('publishButton').disabled = true;
    try {
      const done = await api('publish', 'POST', { note, fingerprint });
      $('noteInput').value = '';
      $('review').close();
      forgetCheck();
      await follow(done.version, done.restarting);
    } catch (error) {
      $('noteError').textContent = error.message;
      if (error.status === 409) state = await api('state').catch(() => state);
    } finally {
      $('publishButton').disabled = false;
    }
  }

  // ---- waiting for the result ----

  function progress(title, stages, text = '', kind = '') {
    $('progressTitle').textContent = title;
    $('progressStages').replaceChildren(...stages.map(([name, status]) => el('li', { class: status },
      status === 'done' ? icon('ok') : status === 'failed' ? icon('warn') : el('span', { class: 'mark' }), name,
      el('span', { class: 'visually-hidden' }, status === 'done' ? ' เสร็จแล้ว' : status === 'now' ? ' กำลังทำ' : ''))));
    $('progressText').className = kind;
    $('progressText').textContent = text;
    const finished = Boolean(kind);
    $('progressClose').hidden = !finished;
    $('progressClose').textContent = kind === 'good' ? 'เสร็จแล้ว' : 'ปิด';
    $('progressOpen').hidden = kind !== 'good' || state.mode === 'pc';
    $('progressSend').hidden = $('progressFlash').hidden = true;
    if (!$('progress').open) $('progress').showModal();
    if (finished) $('progressClose').focus();
  }

  const stagesAt = (at, failed = false) => ['เก็บของเดิมและใส่ไฟล์ใหม่', 'เปิดโปรแกรมใหม่', 'ตรวจว่าใช้งานได้'].map((name, i) =>
    [name, i < at ? 'done' : i === at ? (failed ? 'failed' : 'now') : '']);

  async function follow(version, restarting) {
    let wentDown = false;
    let lastAnswer = Date.now();
    while (restarting) {
      let latest = null;
      try {
        const now = await api('state', 'GET', null, { timeout: 8000 });
        lastAnswer = Date.now();
        state = now;
        latest = now.latest;
        if (now.waiting_for) progress('กำลังใช้งานจริง', stagesAt(1), `${now.waiting_for} แล้วจะเปิดใหม่ให้เอง`);
      } catch (error) {
        if (error.status) throw error;
        wentDown = true;
      }
      if (latest && latest.status !== 'restarting') break;
      if (Date.now() - lastAnswer > 300000) {
        progress('ยังไม่ทราบผล', stagesAt(1, true), 'ติดต่อเครื่องไม่ได้เกิน 5 นาที ตรวจไฟและเครือข่ายของ Pi แล้วเปิดหน้านี้ใหม่เพื่อดูผลในประวัติ', 'bad');
        return;
      }
      if (!state.waiting_for || !latest) {
        progress('กำลังใช้งานจริง', stagesAt(wentDown && latest ? 2 : 1), wentDown && latest ? 'โปรแกรมเปิดแล้ว กำลังดูให้แน่ใจว่าไม่มีปัญหา' : 'อย่าเพิ่งถอดปลั๊ก Pi');
      }
      await wait(2000);
    }
    const { versions } = await api('versions');
    const result = versions.find((v) => v.id === version);
    if (result && result.status === 'live') {
      progress('ใช้งานได้แล้ว', restarting ? stagesAt(3) : stagesAt(3).slice(0, 1), state.mode === 'pc' ? 'บันทึกลงโปรแกรมในคอมเครื่องนี้แล้ว' : 'ถ้าผลไม่เป็นอย่างที่ต้องการ กดประวัติแล้วกลับไปรุ่นก่อนได้', 'good');
    } else if (result && result.status === 'rolled_back') {
      markSeen(result.id);
      progress('ย้อนกลับแล้ว', stagesAt(2, true), `ระบบใช้ของเดิมอยู่และทำงานตามปกติ เพราะ${result.reason} ที่แก้ไว้ยังอยู่ในร่าง`, 'bad');
    } else {
      progress('ยังไม่ทราบผล', stagesAt(2, true), 'ไม่พบผลของรุ่นนี้ กดประวัติเพื่อดูว่าใช้รุ่นไหนอยู่', 'bad');
    }
    const changed = (folder) => embedded && result && result.status === 'live' && result.files.some((f) => folder.test(f.path));
    $('progressSend').hidden = !changed(/^(app|static)\//);
    $('progressFlash').hidden = !changed(/^firmware\//);
    await Editor.reloadAll();
    await Files.refresh();
    await Home.refresh();
  }

  // PTC Voice asks for confirmation and does the update; this page only says that the user wants it.
  const embedded = document.body.classList.contains('embedded');
  async function sendToPi() {
    await Editor.saveAll();
    const count = Files.drafts().length;
    if (count && !(await ask('ยังมีที่แก้ค้างไว้', `${count} ไฟล์ที่ยังไม่ได้กดใช้งานจริงจะไม่ถูกส่งไป`, 'ส่งเฉพาะที่ใช้งานจริงแล้ว'))) return;
    $('progress').close();
    parent.postMessage('ptc-code:send-to-pi', '*');
  }

  async function openFlash() {
    await Editor.saveAll();
    const waiting = Files.drafts().filter((d) => d.path.startsWith('firmware/')).length;
    if (waiting && !(await ask('ยังมีไฟล์ ESP32 ที่แก้ค้างไว้', `${waiting} ไฟล์ที่ยังไม่ได้กดใช้งานจริงจะไม่ถูกลงบอร์ด`, 'ลงเฉพาะที่ใช้งานจริงแล้ว'))) return;
    $('progress').close();
    $('flash').showModal();
  }

  function flashBy(way) {
    $('flash').close();
    parent.postMessage(`ptc-code:flash-${way}`, '*');
  }

  // ---- history ----

  const STATUS = { live: 'ใช้งานได้', rolled_back: 'ย้อนกลับแล้ว', restarting: 'กำลังเปิดใช้', applying: 'กำลังเปิดใช้' };

  async function openHistory() {
    const { versions } = await api('versions');
    const current = versions.find((v) => v.status === 'live');
    const cards = versions.map((version) => {
      const detail = el('div', { class: 'version-diff', hidden: true });
      const more = el('button', { type: 'button', class: 'btn', 'aria-expanded': 'false', onclick: guarded(async () => {
        if (!detail.childElementCount) detail.append(...diffView((await api(`versions/${version.id}/diff`)).files));
        detail.hidden = !detail.hidden;
        more.setAttribute('aria-expanded', String(!detail.hidden));
      }) }, 'ดูที่เปลี่ยน');
      const isCurrent = version === current;
      return el('article', { class: 'version' },
        el('div', { class: 'version-main' }, el('h3', {}, version.note),
          el('p', {}, `${thaiTime(version.at)} โดย ${version.by} · ${version.files.length} ไฟล์`),
          version.status === 'rolled_back' ? el('p', { class: 'why' }, `เพราะ${version.reason}`) : ''),
        el('span', { class: `tag ${version.status}` }, isCurrent ? 'ใช้อยู่ตอนนี้' : STATUS[version.status] || version.status),
        el('div', { class: 'version-actions' }, more, version.status === 'live' && !isCurrent ? restoreButton(version.id) : ''),
        detail);
    });
    if (current) {
      cards.push(el('article', { class: 'version' }, el('div', { class: 'version-main' },
        el('h3', {}, versions.length >= 20 ? 'ก่อนรายการเก่าสุดที่เก็บไว้' : 'ก่อนการแก้ครั้งแรก')), el('div', { class: 'version-actions' }, restoreButton('start'))));
    }
    $('historyList').replaceChildren(...(cards.length ? cards : [el('p', { class: 'list-note' }, 'ยังไม่เคยแก้จากหน้านี้')]));
    if (!$('history').open) $('history').showModal();
  }

  const restoreButton = (id) => el('button', { type: 'button', class: 'btn', onclick: guarded(() => restore(id)) }, 'กลับไปใช้รุ่นนี้');

  async function restore(id) {
    const { job: jobId } = await api('restore', 'POST', { version: id });
    $('history').close();
    progress('กำลังย้อนกลับ', [['ตรวจรุ่นที่จะกลับไปใช้', 'now']], 'ของที่ใช้งานอยู่ยังไม่เปลี่ยน');
    try {
      const job = await followJob(jobId);
      if (!job.ok) {
        const first = job.problems[0];
        progress('ย้อนกลับไม่ได้', [['ตรวจรุ่นที่จะกลับไปใช้', 'failed']], `${job.error || first.message} ของที่ใช้งานอยู่ไม่ได้เปลี่ยน`, 'bad');
        return;
      }
      const { latest } = await api('state');
      await follow(job.version, latest && latest.id === job.version ? latest.restart : true);
    } catch (error) {
      progress('ยังไม่ทราบผล', [], `${error.message} กดประวัติเพื่อดูว่าใช้รุ่นไหนอยู่`, 'bad');
    }
  }

  // ---- start ----

  const seen = () => { try { return localStorage.getItem('code-seen'); } catch (_e) { return ''; } };
  const markSeen = (id) => { try { localStorage.setItem('code-seen', id); } catch (_e) { /* private mode */ } };

  async function start(first) {
    state = first;
    $('where').textContent = state.mode === 'pc' ? 'คอมเครื่องนี้' : 'เครื่องแม่ (Pi)';
    $('lockButton').hidden = state.mode === 'pc';
    if (state.mode === 'pc') $('welcomeLast').textContent = 'เปลี่ยนเฉพาะในคอมเครื่องนี้ แล้วส่งขึ้น Pi หรือลงบอร์ด ESP32 เพื่อให้มีผลจริง';
    const { latest, job } = state;
    if (latest && latest.status === 'rolled_back' && seen() !== latest.id) {
      $('noticeText').textContent = `การแก้ล่าสุด "${latest.note}" ถูกย้อนกลับแล้ว เพราะ${latest.reason} ระบบใช้ของเดิมอยู่`;
      $('notice').hidden = false;
      $('noticeClose').onclick = () => { markSeen(latest.id); $('notice').hidden = true; };
    }
    await Files.refresh();
    await Home.refresh();
    if (latest && latest.status === 'restarting') await follow(latest.id, true);
    else if (job && job.ok && job.kind === 'check') { fingerprint = job.fingerprint; draw(); }
  }

  async function lock() {
    await Editor.saveAll();
    await api('lock', 'POST');
    location.reload();
  }

  Editor.onDraftChange(forgetCheck);
  $('mainButton').addEventListener('click', guarded(() => (fingerprint ? openReview(true) : check())));
  $('publishForm').addEventListener('submit', publish);
  $('historyButton').addEventListener('click', guarded(openHistory));
  $('lockButton').addEventListener('click', guarded(lock));
  $('sendButton').addEventListener('click', guarded(sendToPi));
  $('flashButton').addEventListener('click', guarded(openFlash));
  $('progressFlash').addEventListener('click', guarded(openFlash));
  $('flashWifi').addEventListener('click', () => flashBy('wifi'));
  $('flashUsb').addEventListener('click', () => flashBy('usb'));
  $('progressSend').addEventListener('click', guarded(sendToPi));
  $('progressClose').addEventListener('click', () => $('progress').close());
  $('progress').addEventListener('cancel', (event) => { if ($('progressClose').hidden) event.preventDefault(); });

  return { draw, start, state: () => state, showDraftDiff: guarded(() => openReview(false)) };
})();
