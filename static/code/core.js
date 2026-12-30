'use strict';
// Shared helpers: elements, requests, messages.

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== 'role') node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c !== null && c !== ''));
  return node;
}

function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', `#i-${name}`);
  svg.append(use);
  return svg;
}

const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const fileName = (path) => path.split('/').pop();

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status; // 0 = no answer from the server
  }
}

async function send(url, method, body, timeout) {
  const headers = { 'X-Code-Edit': '1' };
  if (window.STUDIO_TOKEN) headers['X-Studio-Token'] = window.STUDIO_TOKEN;
  if (method !== 'GET') headers['Content-Type'] = 'application/json';
  let response;
  let data = {};
  try {
    response = await fetch(url, {
      method, headers, credentials: 'same-origin', signal: AbortSignal.timeout(timeout),
      body: method === 'GET' ? undefined : JSON.stringify(body || {}),
    });
    data = await response.json().catch(() => ({}));
  } catch (_error) {
    throw new ApiError('ติดต่อเครื่องไม่ได้ ตรวจว่าเครื่องเปิดอยู่และต่อเครือข่ายแล้ว', 0);
  }
  if (!response.ok) {
    const text = typeof data.detail === 'string' ? data.detail : `เครื่องตอบว่าผิดพลาด (${response.status})`;
    throw new ApiError(text, response.status);
  }
  return data;
}

// Every request goes through here. When the login or the unlock ran out, it asks again and then repeats the request.
async function api(path, method = 'GET', body = null, { quiet = false, timeout = 60000 } = {}) {
  for (;;) {
    try {
      return await send(`api/code/${path}`, method, body, timeout);
    } catch (error) {
      const closed = error.status === 401 || error.status === 423;
      if (!closed || quiet) throw error;
      await Gate.open();
    }
  }
}

let toastTimer = 0;
function toast(text) {
  $('toast').textContent = text;
  $('toast').classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.remove('show'), 5000);
}

// Runs a click handler and shows a refusal instead of losing it.
function guarded(work) {
  return async (event) => {
    try {
      await work(event);
    } catch (error) {
      if (!(error instanceof ApiError)) console.error(error);
      toast(error instanceof ApiError ? error.message : 'หน้านี้ขัดข้อง ลองโหลดหน้าใหม่ ร่างที่บันทึกแล้วไม่หาย');
    }
  };
}

function ask(title, text, yes) {
  $('askTitle').textContent = title;
  $('askText').textContent = text;
  $('askYes').textContent = yes;
  const dialog = $('ask');
  dialog.returnValue = 'no';
  dialog.showModal();
  return new Promise((done) => {
    dialog.addEventListener('close', () => done(dialog.returnValue === 'yes'), { once: true });
  });
}

const thaiTime = (iso) => new Date(iso).toLocaleString('th-TH', { day: 'numeric', month: 'short', year: '2-digit', hour: '2-digit', minute: '2-digit' }) + ' น.';
