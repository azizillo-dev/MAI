// Mentor AI — o'quvchi uchun Telegram mini app. Yig'ish (build) bosqichi yo'q: oddiy JS, backend o'zi beradi.
'use strict';

const tg = window.Telegram?.WebApp;
const root = document.getElementById('app');
const query = new URLSearchParams(location.search);
const DEVICE = 'Telegram mini app';
const MAX_PHOTOS = 10;
const MAX_ATTEMPTS = 3;
const POLL_MS = 3000;

let token = null; // faqat xotirada: sahifa qayta ochilsa Telegram ma'lumoti bilan yangidan kiriladi
let me = null;
let invite = query.get('join'); // "KOD_TOKEN" — taklif havolasidan
let screen = 0; // har ekran almashganda oshadi: eski ekranning kech kelgan javobi yangisini buzmaydi

// ------------------------------------------------------------------ Yordamchilar

/** DOM element. Matn doim textNode bo'lib qo'shiladi: serverdan kelgan matn HTML bo'lib ishlamaydi. */
function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

function show(...children) {
  root.replaceChildren(...children.flat(Infinity).filter(Boolean));
  window.scrollTo(0, 0);
}

const spinner = () => h('div', { class: 'center' }, h('div', { class: 'spin', role: 'status', 'aria-label': 'Yuklanmoqda' }));

let toastTimer;
function toast(text, error = false) {
  const el = document.getElementById('toast');
  el.textContent = text;
  el.className = error ? 'on err' : 'on';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = ''; }, 4000);
  if (error) haptic('error');
}

const supports = (version) => Boolean(tg?.isVersionAtLeast(version));

function haptic(type) {
  if (supports('6.1')) tg.HapticFeedback.notificationOccurred(type);
}

function confirmAsk(text) {
  if (!supports('6.2')) return Promise.resolve(window.confirm(text));
  return new Promise((resolve) => { tg.showConfirm(text, resolve); });
}

let onBack = null;
function setBack(fn) {
  onBack = fn;
  if (!supports('6.1')) return;
  if (fn) tg.BackButton.show();
  else tg.BackButton.hide();
}

function guardClosing(on) {
  if (!supports('6.2')) return;
  if (on) tg.enableClosingConfirmation();
  else tg.disableClosingConfirmation();
}

/** Ish tugaguncha tugma o'chiq turadi (ikki marta bosilmasin), xato bo'lsa xabar chiqadi. */
async function busy(el, action) {
  if (el.disabled) return;
  el.disabled = true;
  try {
    await action();
  } catch (e) {
    toast(e.message, true);
  } finally {
    el.disabled = false;
  }
}

function button(label, cls, action) {
  const el = h('button', { class: `btn ${cls}`, type: 'button' }, label);
  el.addEventListener('click', () => busy(el, action));
  return el;
}

function form(submitLabel, action, ...fields) {
  const submit = h('button', { class: 'btn', type: 'submit' }, submitLabel);
  const el = h('form', {}, fields, submit);
  el.addEventListener('submit', (e) => {
    e.preventDefault();
    busy(submit, () => action(Object.fromEntries(new FormData(el))));
  });
  return el;
}

// ------------------------------------------------------------------ API

class ApiError extends Error {
  constructor(code, message, status) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function request(path, { method = 'GET', json, body } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (json) headers['Content-Type'] = 'application/json';
  let r;
  try {
    r = await fetch(`/api/v1${path}`, { method, headers, body: json ? JSON.stringify(json) : body });
  } catch {
    throw new ApiError('NETWORK', "Internet aloqasi yo'q. Tekshirib, qayta urinib ko'ring", 0);
  }
  const data = await r.json().catch(() => null);
  if (r.ok) return data;
  throw new ApiError(data?.error?.code, data?.error?.message || "Server javob bermadi. Birozdan keyin urinib ko'ring", r.status);
}

let signingIn = null;
function signIn() {
  signingIn ??= request('/auth/telegram', { method: 'POST', json: { init_data: tg.initData } })
    .then((r) => { token = r.tokens.access_token; me = r.me; })
    .finally(() => { signingIn = null; });
  return signingIn;
}

/** Token muddati (15 daqiqa) tugasa, Telegram ma'lumoti bilan sezdirmay qayta kiradi. */
async function api(path, options) {
  const used = token;
  try {
    return await request(path, options);
  } catch (e) {
    if (e.status !== 401) throw e;
    if (token === used) await signIn(); // boshqa so'rov allaqachon yangilagan bo'lsa — shart emas
    return request(path, options);
  }
}

// ------------------------------------------------------------------ Sana va formulalar

const MONTHS = ['yanvar', 'fevral', 'mart', 'aprel', 'may', 'iyun', 'iyul', 'avgust', 'sentabr', 'oktabr', 'noyabr', 'dekabr'];
const parseDate = (s) => new Date(/(Z|[+-]\d\d:?\d\d)$/.test(s) ? s : `${s}Z`);

/** Doim Toshkent vaqti (UTC+5) — server xabarlarida ham shunday. */
function formatDue(s) {
  const d = new Date(parseDate(s).getTime() + 5 * 3600e3);
  return `${d.getUTCDate()}-${MONTHS[d.getUTCMonth()]}, ${d.toISOString().slice(11, 16)}`;
}

const isLate = (a) => parseDate(a.due_at) < Date.now();

function dueChip(a) {
  const hours = (parseDate(a.due_at) - Date.now()) / 3600e3;
  if (hours <= 0) return h('span', { class: 'chip bad' }, "Muddati o'tgan");
  if (hours < 1) return h('span', { class: 'chip bad' }, `${Math.ceil(hours * 60)} daqiqa qoldi`);
  if (hours < 24) return h('span', { class: 'chip warn' }, `${Math.floor(hours)} soat qoldi`);
  return h('span', { class: 'chip' }, `${Math.floor(hours / 24)} kun qoldi`);
}

let katexReady = null;
function loadKatex() {
  katexReady ??= new Promise((resolve, reject) => {
    document.head.append(
      h('link', { rel: 'stylesheet', href: 'katex/katex.min.css' }),
      h('script', { src: 'katex/katex.min.js', onload: resolve, onerror: () => { katexReady = null; reject(new Error('katex')); } }),
    );
  });
  return katexReady;
}

/** `$...$` bo'laklari formula bo'lib chiziladi. KaTeX faqat formula uchraganda yuklanadi. */
function mathText(text) {
  return String(text ?? '').split(/(\$[^$]+\$)/).filter(Boolean).map((part) => {
    if (!/^\$[^$]+\$$/.test(part)) return part;
    const el = h('span', { class: 'math' }, part); // yuklanguncha yoki xato bo'lsa asl matn turadi
    loadKatex().then(() => window.katex.render(part.slice(1, -1), el, { throwOnError: false })).catch(() => {});
    return el;
  });
}

// ------------------------------------------------------------------ Kirish va ro'yxatdan o'tish

function emailScreen() {
  screen++;
  setBack(null);
  show(
    h('h1', {}, 'Mentor AI'),
    h('p', { class: 'muted' }, 'Uy vazifangizni rasmga olib yuboring, AI tekshirib beradi. Boshlash uchun emailingizni yozing, kod yuboramiz.'),
    form('Kod olish', async ({ email }) => {
      codeScreen((await request('/auth/email/request', { method: 'POST', json: { email } })).target);
    }, h('label', {}, 'Email', h('input', { name: 'email', type: 'email', autocomplete: 'email', required: true, placeholder: 'ism@gmail.com' }))),
    h('p', { class: 'muted small', style: 'margin-top:14px' }, "Mentor AI ilovasida akkauntingiz bormi? O'sha email bilan kiring, hamma vazifalaringiz shu yerda chiqadi."),
  );
}

function codeScreen(email) {
  screen++;
  setBack(emailScreen);
  show(
    h('h1', {}, 'Kodni kiriting'),
    h('p', { class: 'muted' }, `${email} manziliga kod yubordik. Kelmasa, «Spam» papkasini ham tekshiring.`),
    form('Tasdiqlash', async ({ code }) => {
      const r = await request('/auth/email/verify', { method: 'POST', json: { email, code, device_name: DEVICE } });
      if (r.status === 'logged_in') await signedIn(r.tokens, r.me);
      else registerScreen(r.registration_token);
    }, h('label', {}, 'Kod', h('input', { class: 'code', name: 'code', inputmode: 'numeric', autocomplete: 'one-time-code', pattern: '\\d{4,8}', maxlength: 8, required: true }))),
    h('button', { class: 'btn text', type: 'button', onclick: emailScreen }, 'Boshqa email yoki yangi kod'),
  );
}

function registerScreen(registrationToken) {
  screen++;
  setBack(emailScreen);
  const user = tg.initDataUnsafe?.user ?? {};
  show(
    h('h1', {}, 'Tanishib olaylik'),
    h('p', { class: 'muted' }, "Ismingizni to'g'ri yozing: ustozingiz sizni shu ism bilan ko'radi. Keyin faqat ustoz ruxsati bilan o'zgartiriladi."),
    form(
      "Ro'yxatdan o'tish",
      async (d) => {
        const r = await request('/auth/register/student', {
          method: 'POST',
          json: { ...d, gender: d.gender || null, registration_token: registrationToken, device_name: DEVICE },
        });
        await signedIn(r.tokens, r.me);
      },
      h('label', {}, 'Ism', h('input', { name: 'first_name', required: true, minlength: 2, maxlength: 40, autocomplete: 'given-name', value: user.first_name })),
      h('label', {}, 'Familiya', h('input', { name: 'last_name', required: true, minlength: 2, maxlength: 40, autocomplete: 'family-name', value: user.last_name })),
      h('label', {}, "Tug'ilgan sana", h('input', { name: 'birth_date', type: 'date', required: true, max: new Date().toISOString().slice(0, 10) })),
      h('label', {}, 'Jins (ixtiyoriy)', h('select', { name: 'gender' },
        h('option', { value: '' }, 'Tanlanmagan'), h('option', { value: 'male' }, "O'g'il bola"), h('option', { value: 'female' }, 'Qiz bola'))),
      h('p', { class: 'muted small' }, 'Davom etib, ', legalLink('/terms', 'foydalanish shartlari'), ' va ', legalLink('/privacy', 'maxfiylik siyosati'),
        "ga rozilik bildirasiz. 13 yoshga to'lmagan bo'lsangiz, ota-onangiz roziligi kerak."),
    ),
  );
}

function legalLink(path, label) {
  return h('a', { href: path, onclick: (e) => { e.preventDefault(); tg.openLink(location.origin + path); } }, label);
}

async function signedIn(tokens, user) {
  if (user.role !== 'student') return teacherScreen();
  token = tokens.access_token;
  me = user;
  // Botda START bosilmagan bo'lsa ham xabar kelishi uchun Telegram ruxsat so'raydi
  if (supports('6.9')) await new Promise((resolve) => { tg.requestWriteAccess(resolve); });
  await request('/me/telegram/webapp', { method: 'POST', json: { init_data: tg.initData } });
  haptic('success');
  return start();
}

function teacherScreen() {
  screen++;
  setBack(null);
  show(h('div', { class: 'center' },
    h('h1', {}, "Bu bo'lim o'quvchilar uchun"),
    h('p', { class: 'muted' }, "O'qituvchilar guruh ochish va ishlarni tekshirish uchun Mentor AI ilovasidan foydalanadi.")));
}

// ------------------------------------------------------------------ Bosh sahifa

async function homeScreen() {
  const id = ++screen;
  setBack(null);
  show(spinner());
  const [groups, tasks] = await Promise.all([api('/memberships'), api('/student/assignments')]);
  if (id !== screen) return;

  const open = tasks.filter((a) => !a.submission && (a.allow_late || !isLate(a)));
  const rest = tasks.filter((a) => !open.includes(a)).reverse(); // eng yangisi tepada
  const active = groups.filter((g) => g.status === 'active');
  const pending = groups.filter((g) => g.status === 'pending');
  const summary = open.length ? `${open.length} ta vazifa sizni kutmoqda`
    : groups.length ? "Hozircha topshiriladigan vazifa yo'q" : "Boshlash uchun ustozingiz guruhiga qo'shiling";

  show(
    h('h1', {}, `Salom, ${me.first_name}!`),
    h('p', { class: 'muted' }, summary),
    pending.map((g) => h('div', { class: 'note warn' }, h('b', {}, `«${g.group_name}» guruhi`),
      h('div', {}, "So'rovingiz yuborildi. Ustozingiz tasdiqlagach, vazifalar shu yerda chiqadi."))),
    open.length > 0 && [h('h2', {}, 'Topshirish kerak'), open.map(taskCard)],
    rest.length > 0 && [h('h2', {}, 'Oldingi vazifalar'), rest.map(taskCard)],
    active.length > 0 && [h('h2', {}, 'Guruhlarim'), h('div', { class: 'card list' }, active.map((g) =>
      h('div', {}, h('b', {}, g.group_name), h('div', { class: 'muted small' }, `Ustoz: ${g.teacher.full_name}`))))],
    h('button', { class: `btn ${groups.length ? 'soft' : ''}`, type: 'button', onclick: joinScreen }, "Guruhga qo'shilish"),
    button('Akkauntdan chiqish', 'text danger', signOut),
  );
}

async function signOut() {
  if (!await confirmAsk("Akkauntdan chiqasizmi? Bot xabar yubormaydi, qayta kirish uchun emailga kod kerak bo'ladi.")) return;
  await api('/me/telegram', { method: 'DELETE' });
  await request('/auth/logout', { method: 'POST' }).catch(() => {});
  token = null;
  me = null;
  emailScreen();
}

function taskCard(a) {
  return h('button', { class: 'card task', type: 'button', onclick: () => go(() => taskScreen(a.id)) },
    h('span', { class: 'grow' }, h('b', {}, a.title), h('span', { class: 'muted small' }, `${a.group_name} · ${formatDue(a.due_at)}`)),
    statusChip(a));
}

function statusChip(a) {
  const s = a.submission;
  if (!s) return dueChip(a);
  if (s.status === 'grading') return h('span', { class: 'chip info' }, 'Tekshirilmoqda');
  if (s.status !== 'graded') return h('span', { class: 'chip warn' }, "Ustoz ko'radi");
  return h('span', { class: `chip ${scoreTone(s)}` }, `${s.final_score} / ${s.grading_scale}`);
}

function scoreTone(s) {
  const p = s.final_score / Number(s.grading_scale);
  return p >= 0.7 ? 'ok' : p >= 0.5 ? 'warn' : 'bad';
}

// ------------------------------------------------------------------ Guruhga qo'shilish

function joinScreen() {
  screen++;
  setBack(() => go(homeScreen));
  show(
    h('h1', {}, "Guruhga qo'shilish"),
    h('p', { class: 'muted' }, 'Ustozingiz bergan guruh kodi va parolni kiriting.'),
    form('Davom etish', confirmJoin,
      h('label', {}, 'Guruh kodi', h('input', { name: 'code', required: true, minlength: 4, maxlength: 20, autocapitalize: 'characters', autocomplete: 'off', placeholder: 'K7M4-XQ9P' })),
      h('label', {}, 'Parol', h('input', { name: 'password', required: true, maxlength: 20, inputmode: 'numeric', autocomplete: 'off', placeholder: '4829 1375' }))),
  );
}

/** So'rov yuborishdan oldin o'quvchi guruh va ustoz to'g'riligini ko'radi. */
async function confirmJoin(credentials) {
  const g = await api('/memberships/preview', { method: 'POST', json: { code: credentials.code } });
  screen++;
  setBack(() => go(homeScreen));
  show(
    h('h1', {}, g.group_name),
    h('p', { class: 'muted' }, `Ustoz: ${g.teacher_name} · ${g.members_active} o'quvchi`),
    button("Guruhga so'rov yuborish", '', async () => {
      await api('/memberships', { method: 'POST', json: credentials });
      haptic('success');
      await go(homeScreen);
    }),
    h('button', { class: 'btn text', type: 'button', onclick: () => go(homeScreen) }, 'Bekor qilish'),
  );
}

// ------------------------------------------------------------------ Vazifa

async function taskScreen(taskId) {
  const id = ++screen;
  setBack(() => go(homeScreen));
  show(spinner());
  const a = await api(`/student/assignments/${encodeURIComponent(taskId)}`);
  if (id === screen) renderTask(a);
}

function renderTask(a, resubmitting = false) {
  const id = ++screen;
  guardClosing(false);
  setBack(() => go(homeScreen));
  const s = a.submission;
  show(
    h('h1', {}, a.title),
    h('p', { class: 'muted' }, `${a.group_name} · Ustoz: ${a.teacher_name}`),
    h('p', { class: 'row between' }, h('span', {}, `Muddat: ${formatDue(a.due_at)}`), !s && dueChip(a)),
    a.late_penalty_percent > 0 && !s && h('p', { class: 'small muted' }, `Kechiksangiz, baho ${a.late_penalty_percent}% kamayadi.`),
    // Topshirilgan bo'lsa avval natija, shart pastda
    s && !resubmitting ? [resultSection(a), taskContent(a)] : [taskContent(a), submitSection(a, resubmitting)],
  );
  if (s?.status === 'grading') poll(a.id, id);
}

/** AI tekshirayotganda natijani kutadi. Tarmoq uzilsa ham kutishda davom etadi. */
async function poll(taskId, id) {
  while (id === screen) {
    await new Promise((resolve) => { setTimeout(resolve, POLL_MS); });
    if (id !== screen || document.hidden) continue;
    const a = await api(`/student/assignments/${taskId}`).catch(() => null);
    if (id === screen && a && a.submission?.status !== 'grading') {
      haptic('success');
      renderTask(a);
    }
  }
}

function bookRange(a) {
  const pages = a.page_from == null ? null : a.page_to == null || a.page_to === a.page_from ? `${a.page_from}-bet` : `${a.page_from}–${a.page_to}-betlar`;
  return [pages, a.problems && `misollar: ${a.problems}`].filter(Boolean).join(', ');
}

function taskContent(a) {
  return [
    a.book_title && h('div', { class: 'note info' }, h('b', {}, a.book_title), h('div', {}, bookRange(a))),
    a.instructions && h('div', { class: 'card', style: 'white-space:pre-line' }, mathText(a.instructions)),
    a.image_urls.length > 0 && photos(a.image_urls),
    a.items.length > 0 && [h('h2', {}, `Misollar (${a.items.length})`), h('div', { class: 'card list' }, a.items.map((i) =>
      h('div', { class: 'row' }, h('span', { class: 'num' }, i.number), h('span', { class: 'grow' }, mathText(i.text)))))],
    a.rubric.length > 0 && [h('h2', {}, 'Nimaga qarab baholanadi'), h('div', { class: 'card list' }, a.rubric.map((c) =>
      h('div', { class: 'row' }, h('span', { class: 'grow' }, h('b', {}, c.name), c.description && h('div', { class: 'muted small' }, c.description)), h('b', {}, `${c.weight}%`))))],
  ];
}

function photos(urls) {
  return h('div', { class: 'photos' }, urls.map((url, i) =>
    h('button', { class: 'photo', type: 'button', 'aria-label': `${i + 1}-rasmni kattalashtirish`, onclick: () => viewPhoto(url) },
      h('img', { src: url, alt: '', loading: 'lazy' }))));
}

function viewPhoto(url) {
  const previous = onBack;
  const el = h('button', { class: 'viewer', type: 'button', 'aria-label': 'Rasmni yopish' }, h('img', { src: url, alt: '' }));
  const close = () => { el.remove(); setBack(previous); };
  el.addEventListener('click', close);
  document.body.append(el);
  el.focus();
  setBack(close);
}

function submitSection(a, resubmitting) {
  if (isLate(a) && !a.allow_late) {
    return h('div', { class: 'note bad' }, h('b', {}, "Muddati o'tdi"), h('div', {}, 'Ustoz bu vazifani kechikib topshirishga ruxsat bermagan.'));
  }
  const files = []; // {blob, url}
  const strip = h('div', { class: 'photos' });
  const text = a.source_type === 'text' ? h('textarea', { maxlength: 8000, oninput: update }) : null;
  const send = button('Topshirish', '', submit);
  const camera = h('input', { hidden: true, type: 'file', accept: 'image/*', capture: 'environment', onchange: add });
  const gallery = h('input', { hidden: true, type: 'file', accept: 'image/*', multiple: true, onchange: add });
  const answer = () => text?.value.trim() ?? '';

  async function add(e) {
    const picked = [...e.target.files];
    e.target.value = '';
    for (const file of picked) {
      const blob = await shrink(file);
      if (files.length >= MAX_PHOTOS) {
        toast(`Ko'pi bilan ${MAX_PHOTOS} ta rasm yuborish mumkin`, true);
        break;
      }
      files.push({ blob, url: URL.createObjectURL(blob) });
      update();
    }
  }

  function remove(f) {
    URL.revokeObjectURL(f.url);
    files.splice(files.indexOf(f), 1);
    update();
  }

  function update() {
    strip.replaceChildren(...files.map((f, i) => h('div', { class: 'photo' }, h('img', { src: f.url, alt: `${i + 1}-bet` }),
      h('button', { class: 'remove', type: 'button', 'aria-label': `${i + 1}-betni olib tashlash`, onclick: () => remove(f) }, h('span', {}, '×')))));
    strip.hidden = !files.length;
    guardClosing(files.length > 0 || answer() !== '');
  }

  async function submit() {
    if (!files.length && !answer()) throw new Error('Avval ishingizni rasmga oling');
    if (isLate(a) && !await confirmAsk(a.late_penalty_percent > 0
      ? `Muddati o'tgan. Kechikkan ish uchun baho ${a.late_penalty_percent}% kamaytiriladi. Topshirasizmi?`
      : "Muddati o'tgan. Ish kechikkan deb belgilanadi. Topshirasizmi?")) return;
    const body = new FormData();
    files.forEach((f, i) => body.append('files', f.blob, `bet-${i + 1}.jpg`));
    if (answer()) body.append('text_answer', answer());
    const id = screen;
    send.textContent = 'Yuborilmoqda…';
    try {
      const updated = await api(`/student/assignments/${a.id}/submission`, { method: 'POST', body });
      files.forEach((f) => URL.revokeObjectURL(f.url));
      haptic('success');
      if (id === screen) renderTask(updated);
    } finally {
      send.textContent = 'Topshirish';
    }
  }

  update();
  return [
    h('h2', {}, resubmitting ? 'Qayta topshirish' : 'Ishingizni topshiring'),
    h('p', { class: 'muted small' }, "Har bir betni alohida, yorug' joyda, tekis qilib rasmga oling. Rasm xira bo'lsa, AI to'g'ri tekshira olmaydi."),
    strip, camera, gallery,
    h('div', { class: 'two' },
      h('button', { class: 'btn soft', type: 'button', onclick: () => camera.click() }, 'Rasmga olish'),
      h('button', { class: 'btn soft', type: 'button', onclick: () => gallery.click() }, 'Galereya')),
    text && h('label', {}, 'Matn bilan javob (ixtiyoriy)', text),
    send,
    resubmitting && h('button', { class: 'btn text', type: 'button', onclick: () => renderTask(a) }, 'Bekor qilish'),
  ];
}

/** Telefon rasmi 5–10 MB bo'ladi: yuborishdan oldin ilovadagidek (2200px, 82%) kichraytiramiz. */
async function shrink(file) {
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    const k = Math.min(1, 2200 / Math.max(img.naturalWidth, img.naturalHeight));
    const canvas = h('canvas', { width: Math.round(img.naturalWidth * k), height: Math.round(img.naturalHeight * k) });
    canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
    return await new Promise((resolve) => { canvas.toBlob((b) => resolve(b || file), 'image/jpeg', 0.82); });
  } catch {
    return file; // brauzer ocholmadi — server turini tekshirib, tushunarli xato qaytaradi
  } finally {
    URL.revokeObjectURL(url);
  }
}

// ------------------------------------------------------------------ Natija

function resultSection(a) {
  const s = a.submission;
  if (s.status === 'grading') {
    return h('div', { class: 'card checking' }, h('div', { class: 'spin' }), h('b', {}, 'AI ishingizni tekshirmoqda…'),
      h('span', { class: 'muted small' }, 'Odatda 1 daqiqagacha. Sahifani yopsangiz ham tekshiruv davom etadi.'));
  }
  const again = !isLate(a) && s.teacher_score == null && s.attempt < MAX_ATTEMPTS
    && h('button', { class: 'btn soft', type: 'button', onclick: () => renderTask(a, true) }, 'Qayta topshirish');
  const work = s.file_urls.length > 0 && [h('h2', {}, 'Yuborgan ishingiz'), photos(s.file_urls)];
  if (s.status !== 'graded') {
    return [h('div', { class: 'note warn' }, h('b', {}, 'Ustoz tekshirmoqda'),
      h('div', {}, "Ishingizni ustozingiz shaxsan ko'rib chiqadi. Baho tez orada chiqadi.")), again, work];
  }
  return [
    h('div', { class: 'card row' },
      h('div', { class: `score ${scoreTone(s)}` }, String(s.final_score), h('small', {}, `/ ${s.grading_scale}`)),
      h('div', { class: 'grow' }, h('b', {}, 'Bahoingiz'),
        h('div', { class: 'muted small' }, s.teacher_score != null ? 'Ustoz tasdiqlagan' : 'AI tekshirdi'),
        s.is_late && h('div', { class: 'muted small' }, 'Kechikib topshirilgan'))),
    s.feedback_student && h('div', { class: 'note info' }, h('b', {}, 'Izoh'), h('div', {}, mathText(s.feedback_student))),
    s.teacher_comment && h('div', { class: 'note ok' }, h('b', {}, 'Ustoz izohi'), h('div', {}, s.teacher_comment)),
    s.ai_items.length > 0 && [h('h2', {}, "Misollar bo'yicha"), h('div', { class: 'card list' }, s.ai_items.map((i) => gradedItem(s.id, i)))],
    again,
    work,
  ];
}

const VERDICTS = {
  correct: ["To'g'ri", 'ok'],
  partial: ['Qisman', 'warn'],
  incorrect: ['Xato', 'bad'],
  missing: ["Yo'q", 'bad'],
  unreadable: ["O'qilmadi", 'warn'],
};

function gradedItem(submissionId, item) {
  const [label, tone] = VERDICTS[item.verdict] ?? [item.verdict, ''];
  const wrong = ['partial', 'incorrect', 'missing'].includes(item.verdict);
  const explanation = h('div', {});
  const explain = (text) => explanation.replaceChildren(h('div', { class: 'note info' }, h('div', {}, mathText(text))));
  const ask = button('Nega?', 'soft fit', async () => {
    ask.textContent = '…';
    try {
      const r = await api(`/student/submissions/${submissionId}/items/${encodeURIComponent(item.number)}/explain`, { method: 'POST' });
      ask.remove();
      explain(r.explanation);
    } finally {
      ask.textContent = 'Nega?';
    }
  });
  if (item.explanation) explain(item.explanation);
  return h('div', { class: 'item' },
    h('div', { class: 'row' },
      h('div', { class: 'grow' }, h('b', {}, item.number.length <= 6 ? `${item.number}-misol` : item.number),
        wrong && item.student_answer && h('div', { class: 'muted small' }, 'Javobingiz: ', mathText(item.student_answer))),
      h('span', { class: `chip ${tone}` }, label),
      wrong && !item.explanation && ask),
    explanation);
}

// ------------------------------------------------------------------ Ishga tushish

/** Ekranni ochadi; yuklanmasa "Qayta urinish" ko'rsatadi. */
async function go(open) {
  guardClosing(false);
  try {
    await open();
  } catch (e) {
    screen++;
    setBack(me && open !== homeScreen ? () => go(homeScreen) : null);
    show(h('div', { class: 'center' }, h('p', {}, e.message), h('button', { class: 'btn soft', type: 'button', onclick: () => go(open) }, 'Qayta urinish')));
  }
}

/** Kirgandan keyin: taklif yoki xabardagi vazifa bo'lsa o'shani, bo'lmasa bosh sahifani ochadi. */
async function start() {
  if (invite) {
    const [code, ...rest] = invite.split('_'); // token ichida ham "_" bo'lishi mumkin
    invite = null;
    try {
      return await confirmJoin({ code, invite_token: rest.join('_') });
    } catch (e) {
      toast(e.message, true);
    }
  }
  const task = query.get('a');
  return go(task ? () => taskScreen(task) : homeScreen);
}

async function boot() {
  try {
    await signIn();
  } catch (e) {
    if (e.code === 'TELEGRAM_NOT_LINKED') return emailScreen();
    if (e.code === 'STUDENT_ONLY') return teacherScreen();
    throw e;
  }
  return start();
}

function applyScheme() {
  document.documentElement.dataset.scheme = tg.colorScheme;
  if (!supports('6.1')) return;
  const bg = tg.colorScheme === 'dark' ? '#0b1220' : '#f1f5f9';
  tg.setBackgroundColor(bg);
  if (supports('6.9')) tg.setHeaderColor(bg); // undan eski versiya ixtiyoriy rangda xato beradi
}

if (tg?.initData) {
  tg.ready();
  tg.expand();
  applyScheme();
  tg.onEvent('themeChanged', applyScheme);
  if (supports('6.1')) tg.BackButton.onClick(() => onBack?.());
  go(boot);
} else {
  show(h('div', { class: 'center' }, h('h1', {}, 'Mentor AI'),
    h('p', { class: 'muted' }, 'Bu sahifa Telegram ichida ishlaydi. Botimizni ochib, «Vazifalar» tugmasini bosing.')));
}
