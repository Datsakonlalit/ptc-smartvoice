'use strict';
// First view: how an announcement travels, and the values people change most.

const Home = (() => {
  // What each step does, numbered as in the picture. The files come from the server after the unlock: this script is public.
  const STEPS = [
    ['สั่งประกาศ', 'คนกดประกาศจากหน้าเว็บหรือ PTC Voice หรือตั้งเวลาไว้ล่วงหน้า'],
    ['ดูเวลาและคิว', 'Pi เก็บตารางในฐานข้อมูล ดูนาฬิกา ข้ามวันหยุด และจัดคิวไม่ให้ประกาศชนกัน'],
    ['ทำเสียงพูด', 'Pi ส่งข้อความไปสร้างเสียงผ่านอินเทอร์เน็ต ใส่เสียงกริ่ง แล้วเก็บเป็นไฟล์ ข้อความเดิมครั้งต่อไปใช้ไฟล์เดิม ไม่ต้องใช้เน็ต'],
    ['ส่งคำสั่ง', 'Pi บอกบอร์ดทุกโซนที่เลือกผ่าน Wi-Fi ว่าให้เล่นไฟล์ไหน'],
    ['รับคำสั่ง', 'ESP32 ต่อกับ Pi ค้างไว้ตลอด พอได้คำสั่งก็ตอบรับและแสดงบนจอเล็ก'],
    ['เปิดไฟแอมป์', 'รีเลย์เปิดไฟแอมป์ รอให้แอมป์พร้อม แล้วจึงเล่น จบแล้วรออีกครู่จึงปิด เวลารอตั้งที่หน้าเว็บ เมนูตั้งค่า'],
    ['ดึงเสียงมาเล่น', 'ESP32 ดึงไฟล์เสียงจาก Pi ทาง Wi-Fi แล้วเล่นไปพร้อมกัน ไม่ได้เก็บไฟล์ไว้ในบอร์ด'],
    ['ออกลำโพง', 'PCM5102A แปลงข้อมูลเป็นสัญญาณเสียง ส่งเข้าแอมป์และลำโพง ส่วนนี้เป็นสายและอุปกรณ์ ในโค้ดมีแค่เลขขาที่ต่อ'],
    ['แจ้งผลกลับ', 'ESP32 บอก Pi ว่าเล่นจบหรือมีปัญหา Pi เก็บลงประวัติการประกาศ'],
  ];
  const PANELS = [['คนสั่ง', 8, 150], ['เครื่องแม่ (Pi)', 196, 220], ['บอร์ด ESP32', 508, 220], ['ชุดลำโพง', 786, 166]];
  const NODES = [[18, 52, 130], [208, 52, 196], [208, 128, 196], [208, 204, 196], [520, 204, 196], [520, 128, 196], [520, 52, 196], [796, 52, 146], [208, 300, 196]];
  // [path, step that starts when the data arrives]
  const LINES = [
    ['M148 78H202', 2], ['M306 104V122', 3], ['M306 180V198', 4], ['M404 230H514', 5], ['M618 204V186', 6], ['M618 128V110', 7],
    ['M404 154H462V78H514', 7], ['M716 78H790', 8], ['M618 272V326H410', 9], ['M208 326H83V110', 9],
  ];
  let now = 1;
  let timer = 0;
  let values = [];
  let stepFiles = [];
  let shown = 'values';

  function svg(tag, props, ...children) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
    node.append(...children);
    return node;
  }

  function drawPicture() {
    const parts = [svg('defs', {}, svg('marker', { id: 'flowArrow', viewBox: '0 0 8 8', refX: 6, refY: 4, markerWidth: 7, markerHeight: 7, orient: 'auto' }, svg('path', { d: 'M0 0L8 4L0 8z', class: 'flow-head' })))];
    for (const [name, x, width] of PANELS) {
      parts.push(svg('rect', { x, y: 8, width, height: 264, rx: 12, class: 'flow-panel' }), svg('text', { x: x + 12, y: 34, class: 'flow-panel-name' }, name));
    }
    for (const [d, step] of LINES) {
      parts.push(svg('path', { d, class: 'flow-line', 'marker-end': 'url(#flowArrow)' }), svg('path', { d, class: 'flow-data', 'data-step': step }));
    }
    parts.push(svg('text', { x: 462, y: 222, class: 'flow-word' }, 'คำสั่ง'), svg('text', { x: 462, y: 68, class: 'flow-word' }, 'ไฟล์เสียง'), svg('text', { x: 462, y: 250, class: 'flow-word' }, 'ทาง Wi-Fi'));
    NODES.forEach(([x, y, width], i) => {
      const go = () => { stop(); select(i + 1); };
      const node = svg('g', { class: 'flow-node', role: 'button', tabindex: 0, 'data-step': i + 1, 'aria-label': `ขั้นที่ ${i + 1} ${STEPS[i][0]}` },
        svg('rect', { x, y, width, height: 52, rx: 8 }), svg('circle', { cx: x + 24, cy: y + 26, r: 12 }),
        svg('text', { x: x + 24, y: y + 31, class: 'flow-number' }, String(i + 1)), svg('text', { x: x + 44, y: y + 31 }, STEPS[i][0]));
      node.addEventListener('click', go);
      node.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); go(); } });
      parts.push(node);
    });
    $('flowPicture').replaceChildren(svg('svg', { viewBox: '0 0 960 360', role: 'group', 'aria-label': 'การไหลของข้อมูลตั้งแต่สั่งประกาศจนออกลำโพง' }, ...parts));
  }

  function select(step) {
    now = step;
    for (const node of $('flowPicture').querySelectorAll('[data-step]')) node.classList.toggle('now', Number(node.dataset.step) === step);
    for (const node of $('flowPicture').querySelectorAll('.flow-node')) node.setAttribute('aria-pressed', String(Number(node.dataset.step) === step));
    const [title, text] = STEPS[step - 1];
    const paths = stepFiles[step - 1] || [];
    const known = paths.filter(Files.has);
    const own = values.filter((v) => v.step === step);
    $('flowDetail').replaceChildren(
      el('h3', {}, `${step}. ${title}`), el('p', {}, text),
      el('div', { class: 'flow-files' }, ...known.map((path) => el('button', { type: 'button', class: 'btn', title: path, onclick: Files.open(path) }, Files.title(path))),
        own.length ? el('button', { type: 'button', class: 'btn quiet', onclick: guarded(async () => { await Files.goHome('values')(); showValue(own[0].key); }) }, `ค่าที่ปรับได้ ${own.length} ค่า`) : ''),
      known.length < paths.length ? el('p', { class: 'hint' }, 'ไฟล์ของ ESP32 แก้ได้จาก PTC Voice บนคอม') : '');
  }

  function stop() {
    clearInterval(timer);
    timer = 0;
    $('flowPlay').textContent = 'ดูทีละขั้น';
    $('flowDetail').setAttribute('aria-live', 'polite');
  }

  function play() {
    if (timer) return stop();
    $('flowPlay').textContent = 'หยุด';
    select(1);
    timer = setInterval(() => (now < STEPS.length && !$('welcome').hidden ? select(now + 1) : stop()), 3500);
  }

  function show(view) {
    shown = view;
    $('valuesView').hidden = view !== 'values';
    $('flowView').hidden = view !== 'flow';
    $('welcome').scrollTop = 0;
    if (view !== 'flow') stop();
  }

  // ---- values ----

  function showValue(key) {
    const row = [...document.querySelectorAll('.value')].find((r) => r.dataset.key === key);
    row.scrollIntoView({ block: 'center' });
    row.querySelector('input, select').focus({ preventScroll: true });
  }

  const nameOf = (item, value) => (item.choices.length ? (item.choices.find((c) => c.value === value) || { label: value }).label : `${value} ${item.unit}`);

  function valueRow(item) {
    const id = `value-${item.key.replace(/\W/g, '-')}`;
    const props = { id, disabled: item.locked, 'aria-describedby': `${id}-help ${id}-note` };
    const input = item.choices.length
      ? el('select', props, ...item.choices.map((c) => el('option', { value: c.value, selected: c.value === item.value }, c.label)))
      : el('input', { ...props, type: 'number', min: item.low, max: item.high, step: item.by, value: item.value });
    const changed = item.value !== item.live;
    const note = el('p', { class: `value-note${changed ? ' changed' : ''}`, id: `${id}-note`, role: 'status' }, changed ? `แก้ค้างไว้ ของเดิม ${nameOf(item, item.live)}` : '');
    input.addEventListener('change', guarded(async () => {
      input.disabled = true;
      try {
        await Editor.saveAll();
        await api('values', 'PUT', { key: item.key, value: input.value });
        await Editor.reloadPath(item.path);
        Editor.draftChanged();
        await Files.refresh();
        await refresh();
        const again = $(id);
        if (again) again.focus();
      } catch (error) {
        if (!(error instanceof ApiError)) throw error;
        input.disabled = false;
        note.className = 'value-note wrong';
        note.textContent = error.message;
        input.focus();
      }
    }));
    return el('div', { class: 'value', 'data-key': item.key },
      el('div', { class: 'value-text' }, el('label', { htmlFor: id }, item.label), el('p', { id: `${id}-help` }, item.help)),
      el('div', { class: 'value-input' }, input, item.unit ? el('span', {}, item.unit) : ''),
      el('button', { type: 'button', class: 'btn quiet icon', title: 'ดูในโค้ด', 'aria-label': `ดู${item.label}ในโค้ด`, onclick: Files.open(item.path, item.line) }, icon('files')), note);
  }

  function valueGroup(title, text, items) {
    if (!items.length) return '';
    return el('section', { class: 'value-group' }, el('h3', {}, title), el('p', { class: 'hint' }, text), ...items.map(valueRow));
  }

  async function refresh() {
    ({ values, step_files: stepFiles } = await api('values'));
    const board = values.filter((v) => v.target === 'esp32');
    $('valueList').replaceChildren(
      valueGroup('ในบอร์ด ESP32', 'แก้แล้วต้องลงบอร์ดใหม่จึงจะมีผล', board),
      valueGroup('ใน Pi', Flow.state().mode === 'pc' ? 'แก้แล้วต้องส่งขึ้น Pi จึงจะมีผล' : 'มีผลหลังกดใช้งานจริง', values.filter((v) => v.target === 'pi')));
    select(now);
  }

  drawPicture();
  $('flowPlay').addEventListener('click', play);
  return { refresh, show, view: () => shown };
})();
