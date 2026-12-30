'use strict';
// Sign-in and code password. One dialog, shown on top of whatever the user was doing.

const Gate = (() => {
  let opening = null;
  let step = '';

  const TEXT = {
    login: ['เข้าสู่ระบบ', 'ใช้ชื่อและรหัสเดียวกับหน้าควบคุม', 'รหัสผ่าน', 'เข้าสู่ระบบ'],
    unlock: ['ใส่รหัสหน้าแก้โค้ด', 'เป็นคนละรหัสกับรหัสเข้าสู่ระบบ ถ้าไม่ใช้งาน 30 นาที ระบบจะล็อกเอง', 'รหัสหน้าแก้โค้ด', 'เปิด'],
    disabled: ['หน้าแก้ไขโค้ดยังไม่ได้เปิดใช้', 'บนคอมที่มีโฟลเดอร์โปรเจกต์ พิมพ์ python tools/code_page_on.py ตามด้วย IP ของ Pi', '', 'ตรวจอีกครั้ง'],
    problem: ['เปิดหน้านี้ไม่ได้', '', '', 'ลองอีกครั้ง'],
  };

  function show(next, message = '') {
    step = next;
    const [title, text, label, button] = TEXT[next];
    $('gateTitle').textContent = title;
    $('gateText').textContent = next === 'problem' ? message : text;
    $('gateError').textContent = next === 'problem' ? '' : message;
    $('gatePasswordLabel').textContent = label;
    $('gateButton').textContent = button;
    $('gateUserRow').hidden = next !== 'login';
    $('gatePasswordRow').hidden = !label;
    $('gatePassword').autocomplete = next === 'login' ? 'current-password' : 'off';
    if (!$('gate').open) $('gate').showModal();
    const first = next === 'login' && !$('gateUser').value ? $('gateUser') : label ? $('gatePassword') : $('gateButton');
    first.focus();
  }

  // Resolves with the state once everything is open.
  async function look() {
    try {
      const state = await api('state', 'GET', null, { quiet: true, timeout: 15000 });
      if (state.unlocked) return state;
      show(state.enabled ? 'unlock' : 'disabled');
    } catch (error) {
      if (error.status === 401) show('login');
      else show('problem', error.message);
    }
    return null;
  }

  async function submit(event) {
    event.preventDefault();
    const password = $('gatePassword').value;
    if (!$('gatePasswordRow').hidden && !password) {
      $('gateError').textContent = 'กรุณาใส่รหัส';
      $('gatePassword').focus();
      return;
    }
    const button = $('gateButton');
    button.disabled = true;
    $('gateError').textContent = '';
    button.textContent = 'กำลังตรวจ...';
    try {
      if (step === 'login') await send('api/auth/login', 'POST', { username: $('gateUser').value.trim(), password }, 30000);
      if (step === 'unlock') await api('unlock', 'POST', { password }, { quiet: true });
      $('gatePassword').value = '';
      const state = await look();
      if (state) finish(state);
    } catch (error) {
      if (error.status === 401 && step === 'unlock') show('login');
      else show(step, error.message);
      $('gatePassword').select();
    } finally {
      button.disabled = false;
      button.textContent = TEXT[step][3];
    }
  }

  let finish = () => {};
  function open() {
    opening = opening || new Promise((done) => {
      finish = (state) => {
        opening = null;
        if ($('gate').open) $('gate').close();
        done(state);
      };
      look().then((state) => state && finish(state));
    });
    return opening;
  }

  $('gateForm').addEventListener('submit', submit);
  $('gate').addEventListener('cancel', (event) => event.preventDefault());
  $('gateShow').addEventListener('change', () => { $('gatePassword').type = $('gateShow').checked ? 'text' : 'password'; });
  return { open };
})();
