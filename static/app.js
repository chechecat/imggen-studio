
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
let csrfToken = '';
let currentUser = null;
let nowpayEnabled = false;
let nowpayPoints = false;
let nowpayLegacyAvailable = false;
const generationCreditRates = { turbo: 1, fast: 2, enhanced: 3, videoSecond: 2 };
const api = async (path, opts) => {
  if (csrfToken && opts && opts.method && !['GET', 'HEAD'].includes(String(opts.method).toUpperCase())) {
    opts = { ...opts, headers: { ...(opts.headers || {}), 'X-CSRF-Token': csrfToken } };
  }
  const r = await fetch(path, opts);
  const body = await r.json().catch(() => ({}));
  if (r.status === 401) showAuthGate();
  if (!r.ok) throw Object.assign(new Error(body.error || body.detail || r.statusText), { code: body.code, retry_after: body.retry_after, hourly: body.hourly });
  return body;
};
const esc = (s) => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let toastTimer = null;
function toast(msg, kind) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast' + (kind ? ' ' + kind : '');
  void el.offsetWidth;
  el.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove('show'), kind ? 3000 : 2200);
}

let lbCtx = null;
let lbZoom = 1;
let lbPanX = 0, lbPanY = 0;
let lbInfoOpen = true;
let lbNavList = [];
let lbNavIndex = -1;
let lbWatermarkedSrc = '';
function outputThumbUrl(file) {
  return 'api/out_thumb?file=' + encodeURIComponent(file) + (isVideoFile(file) ? '' : '&wm=2');
}
function lbThumbUrl(url) {
  if (!url) return '';
  if (url.startsWith('out/')) return outputThumbUrl(url.slice(4));
  return url;
}
function updateLbNav() {
  const prev = $('#lb-prev'), next = $('#lb-next'), strip = $('#lb-strip');
  const count = $('#lb-count'), thumbs = $('#lb-strip-thumbs');
  const ok = lbNavList.length > 1 && lbNavIndex >= 0;
  if (prev) { prev.hidden = !ok; prev.disabled = lbNavIndex <= 0; }
  if (next) { next.hidden = !ok; next.disabled = lbNavIndex >= lbNavList.length - 1; }
  if (strip) strip.hidden = !ok;
  if (!ok) { if (thumbs) thumbs.replaceChildren(); return; }
  if (count) count.textContent = `${lbNavIndex + 1} / ${lbNavList.length}`;
  if (thumbs) {
    thumbs.replaceChildren(...lbNavList.map((entry, index) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = index === lbNavIndex ? 'on' : '';
      button.title = entry.cap || '';
      const image = new Image();
      image.loading = 'lazy';
      image.src = entry.thumb || lbThumbUrl(entry.url);
      image.alt = entry.cap || '';
      button.appendChild(image);
      button.onclick = () => openLightbox(entry.url, entry.cap, entry.ctx, false, { list: lbNavList, index });
      return button;
    }));
    thumbs.querySelector('button.on')?.scrollIntoView({ block: 'nearest', inline: 'center' });
  }
}
function lbGo(delta) {
  const i = lbNavIndex + delta;
  if (i < 0 || i >= lbNavList.length) return;
  const e2 = lbNavList[i];
  openLightbox(e2.url, e2.cap, e2.ctx, false, { list: lbNavList, index: i });
}
function applyLbInfo() {
  const side = $('#lb-side');
  const btn = $('#lb-info-toggle');
  if (side) side.hidden = false;
  if (btn) btn.hidden = true;
}
function modelDisplayName(name, key) {
  const low = String(name || '').toLowerCase();
  const k = key || (low.includes('chatr') ? 'chatr'
    : (low.includes('noct') || low.includes('qwen')) ? 'noct' : '');
  if (k) {
    const opt = [...$('#adv-model').options].find(o => o.value === k);
    if (opt) return opt.textContent;
  }
  return name || k || '';
}
function loraDisplayName(file) {
  if (!file) return (state.loraLabels && state.loraLabels['none']) || '无 LoRA（原版底模）';
  return (state.loraLabels && state.loraLabels[file]) || file;
}
function lightboxGenerationMode(mode, route) {
  const names = { edit: '换衣', faceswap: '换脸', compose: '自由组合', smart_pose: '智能姿势', compose_both: '自由组合 · 头像和姿势',
    compose_identity: '自由组合 · 仅头像', compose_pose: '自由组合 · 仅姿势', compose_none: '自由组合 · 纯文生图',
    i2v: '图生视频', merge: '视频拼接', interp: '视频补帧', t2i: '文生图', pose: '姿势迁移' };
  if (mode === 'compose' && route.startsWith('compose_')) return names[route] || names.compose;
  return names[mode] || names[route] || mode || route;
}

let lbRefItems = [];
let lbRefIndex = -1;
function paintLbRef() {
  const entry = lbRefItems[lbRefIndex] || { url: '', cap: '' };
  $('#lb-ref-dialog-img').src = entry.url || '';
  $('#lb-ref-dialog-img').alt = entry.cap || '';
  $('#lb-ref-dialog-cap').textContent = entry.cap || '';
  const multiple = lbRefItems.length > 1;
  const prev = $('#lb-ref-prev'), next = $('#lb-ref-next'), strip = $('#lb-ref-strip');
  prev.hidden = next.hidden = strip.hidden = !multiple;
  prev.disabled = lbRefIndex <= 0;
  next.disabled = lbRefIndex >= lbRefItems.length - 1;
  $('#lb-ref-count').textContent = multiple ? `${lbRefIndex + 1} / ${lbRefItems.length}` : '';
  const thumbs = $('#lb-ref-strip-thumbs');
  if (!multiple) { thumbs.replaceChildren(); return; }
  thumbs.replaceChildren(...lbRefItems.map((item, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = index === lbRefIndex ? 'on' : '';
    button.title = item.cap || '';
    const image = new Image();
    image.loading = 'lazy';
    image.src = item.thumb || item.url;
    image.alt = item.cap || '';
    button.appendChild(image);
    button.onclick = () => { lbRefIndex = index; paintLbRef(); };
    return button;
  }));
  thumbs.querySelector('button.on')?.scrollIntoView({ block: 'nearest', inline: 'center' });
}
function lbRefGo(delta) {
  const index = lbRefIndex + delta;
  if (index < 0 || index >= lbRefItems.length) return;
  lbRefIndex = index;
  paintLbRef();
}
function openLbRefImage(src, label, gallery, index) {
  const dialog = $('#lb-ref-dialog');
  if (Array.isArray(gallery) && gallery.length) {
    lbRefItems = gallery.map(item => ({ ...item }));
    lbRefIndex = Math.max(0, Math.min(Number(index) || 0, lbRefItems.length - 1));
    if (src) lbRefItems[lbRefIndex] = { ...lbRefItems[lbRefIndex], url: src, cap: label || lbRefItems[lbRefIndex].cap };
  } else {
    lbRefItems = [{ url: src, cap: label || '' }];
    lbRefIndex = 0;
  }
  paintLbRef();
  dialog.showModal();
}
function makeLightboxInputRow(jobId, role, label, title = '') {
  const card = document.createElement('button');
  card.type = 'button';
  card.className = 'lb-ref-card';
  const image = new Image();
  image.alt = label + '缩略图';
  image.className = 'nsfw-media';
  image.loading = 'lazy';
  image.src = 'api/jobs/' + encodeURIComponent(jobId) + '/input_thumb/' + role;
  const name = document.createElement('span');
  name.className = 'lb-ref-name';
  name.textContent = label;
  card.append(image, name);
  if (title && title !== label) {
    const detail = document.createElement('span');
    detail.className = 'lb-ref-title';
    detail.textContent = title;
    card.appendChild(detail);
  }
  card.onclick = () => openLbRefImage(
    'api/jobs/' + encodeURIComponent(jobId) + '/input_file/' + role,
    [label, title].filter(Boolean).join(' · '),
  );
  return card;
}
$('#lb-ref-dialog-close').addEventListener('click', () => $('#lb-ref-dialog').close());
$('#lb-ref-prev').addEventListener('click', () => lbRefGo(-1));
$('#lb-ref-next').addEventListener('click', () => lbRefGo(1));
$('#lb-ref-dialog').addEventListener('keydown', event => {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
  event.preventDefault();
  lbRefGo(event.key === 'ArrowLeft' ? -1 : 1);
});
$('#lb-ref-dialog').addEventListener('click', event => {
  if (event.target.id === 'lb-ref-dialog') $('#lb-ref-dialog').close();
});

// ---- 大图对比原图 ----
// 优先级：换衣用 source 原图；自由组合用头像/姿势；图生视频用首帧
const LB_COMPARE_ROLES = [
  ['source', '原图'], ['identity', '头像'], ['pose', '姿势'],
  ['target', '目标图'], ['end_image', '尾帧'], ['outfit_ref', '服装参考'],
];
let lbCompare = null;
let lbCompareOn = false;
const LB_COMPARE_PREF = 'imggen.lbCompare';
// 水印显示偏好：'0' = 已隐藏。记住之后，打开大图、下载都跟着这个选择，
// 不会每换一张图就又回到带水印（那样会导致下载到的也是带水印文件）。
const LB_WM_PREF = 'imggen.lbWatermark';
function lbWatermarkHidden() {
  try { return localStorage.getItem(LB_WM_PREF) === '0'; } catch { return false; }
}
function saveLbWatermarkHidden(hidden) {
  try { localStorage.setItem(LB_WM_PREF, hidden ? '0' : '1'); } catch { /* 隐私模式忽略 */ }
}
// 把 out/ 地址加一个“要原件”的查询参数（服务端返回逐字节未加工文件）
function lbOriginalSrc(src) {
  const u = new URL(src, document.baseURI);
  u.searchParams.set('preview', 'original');
  return u.href;
}
function updateWatermarkSwitch(shown) {
  const toggle = $('#lb-watermark');
  const member = isMember();
  toggle.setAttribute('aria-checked', String(shown));
  toggle.setAttribute('aria-disabled', String(!member));
  toggle.title = member ? (shown ? '关闭水印' : '开启水印') : '开通会员后可关闭水印';
}

// 默认关闭。之前默认开启，把大图切成上下两半（上=原图，下=结果）：
// 同一个场景出现两次，再加上两边各自的水印格，很容易被误认为
// “水印叠了两层、关了还剩一层”。要对比时手动开一次，之后会记住。
function lbComparePreferred() {
  try { return localStorage.getItem(LB_COMPARE_PREF) === '1'; } catch { return false; }
}
function saveLbComparePref(on) {
  try { localStorage.setItem(LB_COMPARE_PREF, on ? '1' : '0'); } catch { /* 隐私模式忽略 */ }
}

function lbCompareTarget(job) {
  const meta = job?.meta || {};
  for (const [role, label] of LB_COMPARE_ROLES) {
    if (meta[role]) return { role, label };
  }
  return null;
}

function setLightboxCompare(on) {
  const media = $('#lb-media');
  const box = $('#lb-cmp');
  const cmpImg = $('#lb-cmp-img');
  const btn = $('#lb-compare');
  const want = Boolean(on) && Boolean(lbCompare) && Boolean(lbCtx?.job);
  lbCompareOn = want;
  media.classList.toggle('comparing', want);
  $('#lightbox').classList.toggle('lb-comparing', want);
  box.hidden = !want;
  btn.setAttribute('aria-checked', String(want));
  btn.title = want ? '关闭原图对比' : '开启原图对比';
  if (want) {
    cmpImg.src = 'api/jobs/' + encodeURIComponent(lbCtx.job.id) +
      '/input_file/' + lbCompare.role;
    $('#lb-cmp-cap').textContent = lbCompare.label;
  } else {
    cmpImg.removeAttribute('src');
    cmpImg.style.transform = '';
    cmpImg.style.cursor = '';
  }
  applyLbTransform();
}

function updateLightboxResolution() {
  const meta = lbCtx?.job?.meta || {};
  const params = lbCtx?.job?.params || {};
  const video = $('#lb-video');
  const width = video.videoWidth || meta.width || params.width;
  const height = video.videoHeight || meta.height || params.height;
  const pixels = width && height ? `${width} × ${height}` : '';
  const profile = meta.video_size || params.video_size || {
    '480 × 832': '480p', '640 × 640': '480p',
    '560 × 936': '560p', '768 × 768': '560p',
    '720 × 1280': '720p', '960 × 960': '720p',
  }[width && height ? `${Math.min(width, height)} × ${Math.max(width, height)}` : ''];
  const value = video.hidden ? '' : [profile, pixels].filter(Boolean).join(' · ');
  $('#lb-resolution-line').hidden = !value;
  $('#lb-resolution-val').textContent = value;
}
$('#lb-video').addEventListener('loadedmetadata', updateLightboxResolution);

function updateLightboxInfo() {
  const info = $('#lb-info');
  if (!info) return;
  if (!lbCtx || !lbCtx.job) {
    info.hidden = true;
    $('#lb-side').hidden = true;
    return;
  }
  $('#lb-side').hidden = false;
  const job = lbCtx.job, item = lbCtx.item || {};
  const m = job.meta || {}, p = job.params || {};
  const route = job.route || m.route || job.mode || m.mode || '';
  const isVideo = !$('#lb-video').hidden;
  const strength = m.lora_strength != null ? m.lora_strength : p.lora_strength;
  let model = '', lora = '';
  if (isVideo) {
    model = route === 'i2v'
      ? videoModelName(m.video_model || p.video_model)
      : (route === 'merge' ? '视频拼接' : route === 'interp' ? '视频补帧' : '');
    const videoModel = m.video_model || p.video_model;
    lora = videoModel === 'minimax' ? minimaxVideoLora(p.steps ?? m.steps) : videoModel === 'turbowan' ? '无' : '无（官方加速已合并）';
  } else {
    const rawModel = m.model || p.model || '';
    const rawLora = m.lora || p.lora || '';
    const rawKey = m.model_key || p.model_key
      || (String(rawLora).toLowerCase().includes('chatr') ? 'chatr' : '');
    model = modelDisplayName(rawModel, rawKey);
    lora = loraDisplayName(rawLora);
  }
  const rawLoraName = m.lora || p.lora || '';
  $('#lb-model-label').textContent = isVideo ? '视频模型：' : '底模：';
  $('#lb-model-val').textContent = model || '';
  $('#lb-model-line').hidden = !model;
  $('#lb-lora-val').textContent = isVideo
    ? lora
    : (rawLoraName && rawLoraName !== 'none'
      ? `${lora}${strength != null ? `（${strength}）` : ''}`
      : lora);
  const prompt = item.prompt || item.prompt_user || item.prompt_final || m.prompt || '';
  const negative = isVideo ? '' : (item.negative || m.negative || '');
  const negativeBody = $('#lb-negative-prompt');
  $('#lb-prompt-label').textContent = isVideo ? '提示词' : '正向提示词';
  $('#lb-prompt').textContent = prompt || '';
  negativeBody.textContent = negative || (Object.hasOwn(m, 'negative') ? '未填写' : '无记录');
  negativeBody.classList.toggle('is-empty', !negative);
  $('#lb-negative-section').hidden = isVideo;
  $('#lb-copy-negative').hidden = !negative;
  $('#lb-negative-note').hidden = !negative || Boolean(item.negative) || m.negative_applied !== false;
  const tpl = m.prompt_template || job.prompt_template || item.prompt_template || '';
  $('#lb-prompt-box').hidden = isVideo && !prompt && !tpl;
  $('#lb-prompt-head').hidden = !prompt;
  $('#lb-prompt').hidden = !prompt;
  $('#lb-template-line').hidden = !tpl;
  $('#lb-template-val').textContent = tpl || '';

  const steps = m.steps != null ? m.steps : p.steps;
  const cfg = m.cfg != null ? m.cfg : p.cfg;
  const seed = item.seed != null ? item.seed : m.seed;
  const setLine = (id, val, suffix) => {
    const line = $('#' + id + '-line');
    const box = $('#' + id + '-val');
    const empty = val === undefined || val === null || val === '';
    line.hidden = empty;
    box.textContent = empty ? '' : String(val) + (suffix || '');
  };
  setLine('lb-steps', steps, '');
  setLine('lb-cfg', isVideo ? null : cfg, '');
  setLine('lb-seed', seed, '');
  const elapsed = item && typeof item.gen_seconds === 'number' ? item.gen_seconds.toFixed(1) : '';
  setLine('lb-elapsed', elapsed, ' 秒');

  const rows = [
    ['任务', job.id],
    ['时间', job.created],
    ['模式', lightboxGenerationMode(m.mode || job.mode, route)],
  ];
  if (isVideo) {
    rows.push(
      ['画面方向', m.orientation === 'portrait' ? '竖屏' : m.orientation === 'square' ? '方形'
        : m.orientation === 'landscape' ? '横屏' : m.orientation],
      ['视频时长', m.duration ? `${m.duration} 秒` : ''],
      ['帧数', m.length],
    );
  } else {
    rows.push(['尺寸', (m.width || p.width) && (m.height || p.height)
      ? `${m.width || p.width} × ${m.height || p.height}` : (m.ratio || '')]);
  }
  const shown = rows.filter(([, v]) => v !== undefined && v !== null && v !== '');
  const taskInfo = $('#lb-task-info');
  taskInfo.innerHTML = shown.map(([k, v]) =>
    `<div class="lb-row"><span>${esc(k)}</span><span>${esc(String(v))}</span></div>`).join('');
  const mode = m.mode || job.mode || '';
  const badge = $('#lb-mode-badge');
  badge.textContent = queueModeLabels[mode] || lightboxGenerationMode(mode, route) || '';
  badge.hidden = !badge.textContent;
  const statusLabels = { queued: '等待中', running: '正在生成', done: '生成成功', failed: '生成失败', canceled: '已取消' };
  const statusEl = $('#lb-status');
  statusEl.textContent = statusLabels[job.status] || '';
  statusEl.dataset.status = job.status || '';
  statusEl.hidden = !statusEl.textContent;
  $('#lb-reuse').hidden = !job.id || !['edit', 'faceswap', 'compose', 'smart_pose', 'i2v'].includes(mode);
  const generic = m.reference_layout === 'generic';
  const inputs = [
    ['identity', generic ? '图1' : '头像', 'identity_label'],
    ['pose', generic ? '图2' : '姿势', 'pose_label'],
    ['source', isVideo ? '首帧图' : '原图', 'source_label'],
    ['target', '目标照片', 'target_label'],
    ['end_image', '尾帧图', 'end_label'],
    ['outfit_ref', generic ? '图3' : '服装参考图', 'outfit_label'],
    ['edit_outfit_1', '服装图1', 'outfit_label'],
    ['edit_outfit_2', '服装图2', ''],
  ];
  const refInfo = $('#lb-ref-info');
  refInfo.replaceChildren();
  for (const [role, label, titleKey] of inputs) {
    if (!m[role]) continue;
    let title = titleKey ? m[titleKey] : '';
    if (role === 'outfit_ref' && !title) title = m.image3_label || '';
    refInfo.append(makeLightboxInputRow(job.id, role, label, title));
  }
  if (!refInfo.children.length) {
    refInfo.innerHTML = '<div class="lb-row"><span>参考素材</span><span>未使用参考图</span></div>';
  }
  $('#lb-detail').hidden = true;
  info.hidden = false;
}
function openLightbox(url, cap, ctx, expand, nav) {
  const isVid = /\.(webm|mp4)(\?|$)/i.test(url);
  const img = $('#lb-img'), vid = $('#lb-video');
  const media = new URL(url, document.baseURI);
  const outputs = new URL('out/', document.baseURI);
  media.searchParams.delete('preview');
  lbWatermarkedSrc = !isVid && media.origin === outputs.origin && media.pathname.startsWith(outputs.pathname) &&
    /\.(png|webp|jpe?g)$/i.test(media.pathname) ? media.href : '';
  const watermarkHidden = Boolean(lbWatermarkedSrc) && isMember() && lbWatermarkHidden();
  $('#lb-watermark').hidden = !lbWatermarkedSrc;
  updateWatermarkSwitch(!watermarkHidden);
  if (nav && Array.isArray(nav.list)) {
    lbNavList = nav.list;
    lbNavIndex = nav.index;
  } else {
    const i = lbNavList.findIndex(x => x.url === url);
    if (i >= 0) lbNavIndex = i;
    else { lbNavList = []; lbNavIndex = -1; }
  }
  lbCtx = ctx || null;
  updateFavoriteButton();
  // 原图对比：只有图片、且该任务确实有输入图时才提供
  lbCompare = isVid ? null : lbCompareTarget(lbCtx?.job);
  $('#lb-compare').hidden = !lbCompare;
  setLightboxCompare(Boolean(lbCompare) && lbComparePreferred());
  lbZoom = 1;
  lbPanX = 0;
  lbPanY = 0;
  lbDrag = null;
  img.style.zoom = '';
  img.style.transform = '';
  img.style.cursor = '';
  $('#lightbox').classList.remove('zooming');
  lbInfoOpen = true;
  applyLbInfo();
  if (isVid) {
    img.hidden = true; img.src = '';
    vid.hidden = false; vid.src = url; vid.muted = false; vid.controls = true;
    const p = vid.play(); if (p && p.catch) p.catch(() => {});
  } else {
    vid.hidden = true; vid.pause(); vid.removeAttribute('src'); vid.load();
    img.hidden = false;
    const plainSrc = lbWatermarkedSrc || url;
    img.src = watermarkHidden ? lbOriginalSrc(plainSrc) : plainSrc;
  }
  $('#lb-cap').textContent = cap || '';
  const db = $('#lb-detail-body');
  if (db) db.hidden = false;
  const dbtn = $('#lb-detail');
  if (dbtn) dbtn.hidden = true;
  $$('#lb-prompt-box .lb-prompt').forEach(prompt => prompt.classList.add('expanded'));
  updateLightboxInfo();
  updateLightboxResolution();
  setLbTab('prompt');
  $('#lightbox').hidden = false;
  updateLbNav();
}
function closeLightbox() {
  $('#lightbox').hidden = true;
  lbWatermarkedSrc = '';
  $('#lb-img').src = '';
  $('#lb-img').style.zoom = '';
  $('#lb-img').style.transform = '';
  $('#lb-img').style.cursor = '';
  $('#lightbox').classList.remove('zooming');
  lbZoom = 1;
  lbPanX = 0;
  lbPanY = 0;
  lbDrag = null;
  const vid = $('#lb-video');
  vid.pause(); vid.removeAttribute('src'); vid.load();
  lbNavList = [];
  lbNavIndex = -1;
  updateLbNav();
  lbCtx = null;
  lbCompare = null;
  lbCompareOn = false;
  $('#lb-media').classList.remove('comparing');
  $('#lightbox').classList.remove('lb-comparing');
  $('#lb-cmp').hidden = true;
  $('#lb-cmp-img').removeAttribute('src');
  $('#lb-cmp-img').style.transform = '';
  $('#lb-compare').hidden = true;
  if (queueTaskSuspended) {
    queueTaskSuspended = false;
    const entry = previewedEntry;
    if (entry) setTimeout(() => { if (!queueTaskSuspended) openQueueTask(entry); }, 0);
  }
}
function applyLbTransform() {
  const img = $('#lb-img');
  const transform = `translate(${lbPanX}px, ${lbPanY}px) scale(${lbZoom})`;
  img.style.transform = transform;
  img.style.cursor = lbZoom > 1 ? (lbDrag ? 'grabbing' : 'grab') : '';
  // 对比时两张图共用同一 transform，缩放平移才具有可比性
  if (lbCompareOn) {
    const cmp = $('#lb-cmp-img');
    if (cmp) {
      cmp.style.transform = transform;
      cmp.style.cursor = img.style.cursor;
    }
  }
  $('#lightbox').classList.toggle('zooming', lbZoom > 1);
}
$('#lb-media').addEventListener('wheel', e => {
  if (!$('#lb-video').hidden) return;          // 视频交给自己处理
  if ($('#lb-img').hidden && !lbCompareOn) return;
  e.preventDefault();
  const img = $('#lb-img');
  const anchor = e.target && e.target.id === 'lb-cmp-img' ? $('#lb-cmp-img') : img;
  const r = anchor.getBoundingClientRect();
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  const old = lbZoom;
  lbZoom = Math.min(4, Math.max(0.25, lbZoom + (e.deltaY < 0 ? 0.1 : -0.1)));
  const factor = lbZoom / old;
  lbPanX += (cx - e.clientX) * (factor - 1);
  lbPanY += (cy - e.clientY) * (factor - 1);
  if (lbZoom <= 1) { lbZoom = 1; lbPanX = 0; lbPanY = 0; }
  applyLbTransform();
}, { passive: false });
let lbDrag = null;
$('#lb-media').addEventListener('mousedown', e => {
  if (!$('#lb-video').hidden) return;
  if ($('#lb-img').hidden || lbZoom <= 1) return;
  e.preventDefault();
  lbDrag = { x: e.clientX, y: e.clientY, px: lbPanX, py: lbPanY };
  applyLbTransform();
});
document.addEventListener('mousemove', e => {
  if (!lbDrag) return;
  e.preventDefault();
  lbPanX = lbDrag.px + (e.clientX - lbDrag.x);
  lbPanY = lbDrag.py + (e.clientY - lbDrag.y);
  applyLbTransform();
});
document.addEventListener('mouseup', () => {
  if (!lbDrag) return;
  lbDrag = null;
  applyLbTransform();
});
$('#lb-info-toggle').addEventListener('click', () => {
  lbInfoOpen = true;
  applyLbInfo();
});
$('#lb-info-close').addEventListener('click', () => {
  lbInfoOpen = false;
  applyLbInfo();
});
$('#lb-prev').addEventListener('click', () => lbGo(-1));
$('#lb-next').addEventListener('click', () => lbGo(1));
$('#lb-compare').addEventListener('click', () => {
  setLightboxCompare(!lbCompareOn);
  saveLbComparePref(lbCompareOn);
});
// 原图可能已被清理（tmp/ 会定期回收）：不要留一张破图，直接收起对比并隐藏按钮
$('#lb-cmp-img').addEventListener('error', () => {
  if (!lbCompareOn) return;
  setLightboxCompare(false);
  $('#lb-compare').hidden = true;
});
function setLbTab(name) {
  $$('#lb-tabs button').forEach(button => {
    const active = button.dataset.lbTab === name;
    button.classList.toggle('on', active);
    button.setAttribute('aria-selected', String(active));
  });
  for (const tab of ['prompt', 'refs', 'params']) {
    const pane = $('#lb-pane-' + tab);
    if (pane) pane.hidden = tab !== name;
  }
}
$('#lb-tabs').addEventListener('click', event => {
  const button = event.target.closest('button[data-lb-tab]');
  if (button) setLbTab(button.dataset.lbTab);
});
$('#lb-reuse').addEventListener('click', async () => {
  const ctx = lbCtx;
  if (!ctx?.job) return;
  const job = ctx.job;
  const mode = workbenchModeOf(job) || job.mode || 'compose';
  queueTaskSuspended = false;
  closeLightbox();
  try {
    await regenerateFromJob({ job, mode });
    showView('workbench');
    toast('已复用生成参数到工作台');
  } catch (error) {
    toast('复用失败：' + error.message);
  }
});
$('#lb-watermark').addEventListener('click', () => {
  if (!lbWatermarkedSrc) return;
  // 非会员：直接说清楚这是会员权益，不要静默无反应。
  // 真正的门禁在服务端（out_file 对 preview=original 返 403），
  // 这里只是把“为什么点不动”告诉用户。
  if (!isMember()) {
    toast('去除水印是会员权益，可在个人设置购买开通。', 'warn');
    return;
  }
  const image = $('#lb-img');
  // 当前屏幕上是否就是带水印那版
  const showingWm = image.src === lbWatermarkedSrc;
  image.src = showingWm ? lbOriginalSrc(lbWatermarkedSrc) : lbWatermarkedSrc;
  saveLbWatermarkHidden(showingWm);
  updateWatermarkSwitch(!showingWm);
});
$('#lb-download').addEventListener('click', () => {
  const image = $('#lb-img'), video = $('#lb-video');
  // 下载跟屏幕上看到的一致：隐藏了水印就下原件，否则下带水印版本。
  // 不能用 lbWatermarkedSrc 优先——那样即使你刚关掉水印，下回来的仍是带水印图。
  // （实测教训：用户把带水印的下载图当参考图回传，水印就永久烤进了后续结果）
  const src = (!video.hidden && (video.currentSrc || video.src))
    || image.currentSrc || image.src || lbWatermarkedSrc;
  if (!src) return;
  const link = document.createElement('a');
  link.href = src;
  link.download = decodeURIComponent((src.split('/').pop() || 'download').split('?')[0]);
  document.body.appendChild(link);
  link.click();
  link.remove();
});
async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) { /* 继续用回退方案 */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;left:-9999px;top:0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch (e) { return false; }
}
$$('#lb-prompt-box [data-copy-prompt]').forEach(button => {
  button.addEventListener('click', async () => {
    const text = document.getElementById(button.dataset.copyPrompt).textContent;
    if (!text) return;
    const ok = await copyText(text);
    toast(ok ? '提示词已复制' : '复制失败，请手动选择');
  });
});
document.addEventListener('keydown', e => {
  if ($('#lightbox').hidden) return;
  if (e.key === 'ArrowLeft') { e.preventDefault(); lbGo(-1); }
  else if (e.key === 'ArrowRight') { e.preventDefault(); lbGo(1); }
});
$('#lb-detail').addEventListener('click', () => {
  const body = $('#lb-detail-body');
  const open = body.hidden;
  body.hidden = !open;
  $$('#lb-prompt-box .lb-prompt').forEach(prompt => prompt.classList.toggle('expanded', open));
  $('#lb-detail').textContent = open ? '收起详情 ▴' : '展开详情 ▾';
});
$('#lb-close').addEventListener('click', closeLightbox);
$('#lightbox').addEventListener('click', e => {
  if (e.target.closest('.lb-side')) return;
  if (e.target.closest('button')) return;
  if (e.target.tagName === 'IMG' || e.target.tagName === 'VIDEO') return;
  closeLightbox();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('#lightbox').hidden) closeLightbox(); });
$('#stage').addEventListener('click', e => {
  const job = state.lastJob;
  const item = job && (job.items || []).find(it => it.file === state.lastFile);
  const ctx = job ? { job, item: item || null } : null;
  if (e.target.tagName === 'IMG') openLightbox(e.target.src, '生成结果', ctx);
  else if (e.target.closest('.video-result-preview')) {
    const video = $('#stage video');
    openLightbox(video.currentSrc || video.src, '生成视频结果', ctx);
  }
});
['#recent-images', '#recent-videos'].forEach(sel => {
  const box = $(sel);
  if (!box) return;
  box.addEventListener('click', e => {
    const queueButton = e.target.closest('.recent-add-chain');
    if (queueButton) { queueRecentVideo(queueButton); return; }
    const useButton = e.target.closest('.recent-first-frame');
    if (useButton) {
      useRecentImageAsFirstFrame(useButton);
      return;
    }
    const f = e.target.dataset ? e.target.dataset.file : '';
    const ctx = f && state.recentMap ? state.recentMap[f] : null;
    const files = sel === '#recent-images' ? (state.recentImages || []) : (state.recentVideos || []);
    const navList = files.map(file => ({ url: 'out/' + file, cap: '最近生成',
      ctx: state.recentMap ? state.recentMap[file] : null }));
    const idx = files.indexOf(f);
    const nav = idx >= 0 ? { list: navList, index: idx } : null;
    if (e.target.tagName === 'IMG') openLightbox(f ? 'out/' + f : e.target.src, '最近生成', ctx, false, nav);
    else if (e.target.tagName === 'VIDEO') openLightbox(e.target.currentSrc || e.target.src, '最近生成', ctx, false, nav);
  });
});
document.addEventListener('mouseover', e => {
  const v = e.target.closest && e.target.closest('video[data-hover="1"]');
  if (v) {
    if (document.body.classList.contains('nsfw-on') && !v.classList.contains('revealed')) return;
    const p = v.play(); if (p && p.catch) p.catch(() => {});
  }
});
document.addEventListener('mouseout', e => {
  const v = e.target.closest && e.target.closest('video[data-hover="1"]');
  if (v) { v.pause(); try { v.currentTime = 0; } catch (err) { /* 忽略 */ } }
});

/* 右上角的遮罩按钮控制模糊效果，浏览器保留上次选择。 */
let nsfwOn = false;
try { nsfwOn = localStorage.getItem('studio.nsfw') === '1'; } catch (e) { /* 忽略 */ }
function applyNsfw() {
  document.body.classList.toggle('nsfw-on', nsfwOn);
  if (nsfwOn) $$('.nsfw-media').forEach(el => el.classList.remove('revealed'));
  const hud = $('#hud-mask');
  if (hud) {
    hud.setAttribute('aria-checked', String(nsfwOn));
    hud.title = nsfwOn ? '关闭模糊遮罩' : '开启模糊遮罩';
  }
}
function toggleNsfw() {
  nsfwOn = !nsfwOn;
  try { localStorage.setItem('studio.nsfw', nsfwOn ? '1' : '0'); } catch (e) { /* 忽略 */ }
  applyNsfw();
}
let adultUnlocked = false;
const ADULT_VISIBILITY_PREF = 'studio.adultVisibility.';
// 会员：两项权益（去水印 / 无审查）的前置条件。
// 管理员恒放行，别让他们被自己的界面挡住。
function isMember() {
  return Boolean(currentUser?.role === 'admin' || currentUser?.is_member);
}
// 无审查能不能看：由后端算好放在 adult_access 里（会员 + 18+ 确认）。
// 前端不要再拼一遍条件 —— 拆开写过一次，结果和后端漂移了。
function adultAccessAllowed() {
  return Boolean(currentUser?.adult_access);
}
function restoreAdultVisibility() {
  if (!adultAccessAllowed()) return false;
  try { return localStorage.getItem(ADULT_VISIBILITY_PREF + currentUser.id) !== 'off'; } catch { return true; }
}
function setAdultVisibility(visible) {
  adultUnlocked = visible && adultAccessAllowed();
  try {
    localStorage.setItem(ADULT_VISIBILITY_PREF + currentUser.id, adultUnlocked ? 'on' : 'off');
  } catch { /* 保留当前页面的状态 */ }
  applyAdultGate();
  renderMemberRows();
}
function applyAdultGate() {
  document.body.classList.toggle('adult-locked', !adultUnlocked);
  if (!adultUnlocked) {
    const drawer = $('#prompt-drawer');
    if (drawer?.open) drawer.close();
  }
  if (state.prompts.length) {
    if (typeof renderPromptTabs === 'function') renderPromptTabs();
    if (typeof renderPrompts === 'function' && $('#prompt-grid')) renderPrompts($('#prompt-search').value || '');
    if (typeof renderPromptDrawerCards === 'function' && $('#prompt-drawer').open) renderPromptDrawerCards();
    if (typeof renderQuickPrompts === 'function') renderQuickPrompts();
  }
  if (typeof renderCostumeCatalog === 'function') renderCostumeCatalog();
  if (typeof renderCostumeSuggestions === 'function') renderCostumeSuggestions();
  if (typeof renderPoseTabs === 'function' && $('#pose-tabs')) renderPoseTabs();
  if ($('#pose-grid')) {
    if (state.poseSource === 'vnccs' && typeof renderVnccsPoses === 'function') renderVnccsPoses($('#pose-search').value || '');
    else if (typeof renderPosesScr === 'function') renderPosesScr($('#pose-search').value || '');
  }
  if (typeof renderPicks === 'function') renderPicks();
}
async function refreshAdultCatalogs() {
  state.prompts = [];
  state.promptCategories = [];
  state.poses = [];
  state.poseCategories = [];
  state.posesFailed = false;
  try { await ensurePromptsLoaded(); } catch (e) { /* 忽略 */ }
  renderPromptTabs();
  renderPrompts($('#prompt-search').value || '');
  renderQuickPrompts();
  if ($('#prompt-drawer')?.open) {
    promptDrawerCatalogReady = false;
    loadPromptDrawerCatalog();
  }
  if (state.view === 'poses') {
    state.poses = [];
    await loadPoses();
  }
}

// 无审查内容：会员身份 + 本人 18+ 确认即可，不需要管理员逐人授权。
// 这个函数保留成兼容层：没资格的用户碰到成人内容时给出清楚的提示，
// 而不是静默地少显示几条内容。
async function unlockAdult() {
  if (adultUnlocked) return true;
  toast(isMember() ? '请到个人设置 → 无审查内容，确认 18+ 声明后开启'
                   : '无审查内容属于会员权益，开通会员后可自行开启', 'warn');
  return false;
}
document.querySelectorAll('[data-adult-unlock]').forEach(b => b.addEventListener('click', unlockAdult));
document.addEventListener('click', e => {
  const m = e.target.closest && e.target.closest('.nsfw-media');
  if (m && nsfwOn && !m.classList.contains('revealed')) {
    m.classList.add('revealed');
    if (m.hasAttribute('data-material-zoom')) return;
    e.preventDefault(); e.stopPropagation();
    if (m.tagName === 'VIDEO') { const p = m.play(); if (p && p.catch) p.catch(() => {}); }
  }
}, true);
applyNsfw();
const state = {
  view: 'workbench',
  mode: null,
  platform: localStorage.getItem('studio.platform') || 'autodl',
  referenceDrafts: { compose: { identity: null, pose: null }, smart_pose: { identity: null, pose: null } },
  get identity() { return this.referenceDrafts[referenceDraftMode()].identity; },
  set identity(value) { this.referenceDrafts[referenceDraftMode()].identity = value; },
  get pose() { return this.referenceDrafts[referenceDraftMode()].pose; },
  set pose(value) { this.referenceDrafts[referenceDraftMode()].pose = value; },
  fsIdentity: null,
  source: null,
  target: null,
  i2vImage: null,
  i2vEndImage: null,
  videoChain: [],
  longRunning: false,
  longQueueJob: null,
  longCancel: false,
  portraits: [],
  portraitsLoading: false,
  portraitsFailed: false,
  faceswapSuggest: [],
  identitySuggest: [],
  poseSuggest: [],
  posesLoading: false,
  posesFailed: false,
  poses: [],
  promptDrafts: {},
  avatarMeta: { categories: [], hairs: [], hairstyles: [] },
  avatarTab: 'all',
  avatarHair: '',
  avatarPage: 1,
  posePage: 1,
  poseTab: 'all',
  posePeopleFilter: new Set(),
  poseSource: 'white',
  vnccsGroups: [],
  vnccsRepo: '',
  vnccsPage: 1,
  historyPage: 1,
  historyImagePage: 1,
  historyVideoPage: 1,
  historyRows: [],
  historyMedia: 'images',
  historyMode: 'all',
  historyPromptFilters: { images: '', videos: '' },
  historyLoadError: false,
  poseCategories: [],
  prompts: [],
  promptCategories: [],
  promptTab: 'all',
  jobQueue: [],
  workbenchJobs: new Map(),
  cancelingJob: null,
  progressExpected: 55,
  resultsByMode: new Map(),
  resultStatusByMode: new Map(),
  lastJob: null,
  lastFile: null,
  favorites: [],
  loraLabels: {},
};

/* ---------- 视图 ---------- */
function showView(name) {
  state.view = name;
  $$('.view').forEach(v => v.hidden = v.id !== 'view-' + name);
  $$('button[data-view]').forEach(button => {
    const active = button.dataset.view === (name === 'outfit-builder' ? 'costumes' : name);
    button.classList.toggle('on', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  updateModeTabs();
  const headerMenu = $('#header-menu');
  if (headerMenu) headerMenu.open = false;
  if (name === 'avatars') loadPortraits();
  if (name === 'costumes') loadSavedCostumes();
  if (name === 'poses') { if (state.poseSource === 'vnccs') loadVnccsPoses(); else loadPoses(); }
  if (name === 'prompts') { loadPrompts(); window.scrollTo(0, 0); }
  if (name === 'queue') { renderJobQueue(); restoreWorkbenchJobs(); window.scrollTo(0, 0); }
  if (name === 'history') {
    setHistoryMedia('images');
    loadHistory();
  }
  if (name === 'favorites') renderFavorites();
  if (name === 'settings') loadSettings();
  if (name === 'admin') loadAdmin();
}
$$('button[data-view]').forEach(b => b.addEventListener('click', () => {
  showView(b.dataset.view);
  if (b.closest('.studio-sidebar')) window.scrollTo(0, 0);
}));

document.addEventListener('click', event => {
  const menu = $('#header-menu');
  if (menu && menu.open && !menu.contains(event.target)) menu.open = false;
});

const loadingDefaultPrompts = new Set();
async function loadDefaultPrompt(mode) {
  if (state.promptDrafts[mode] || loadingDefaultPrompts.has(mode)) return;
  loadingDefaultPrompts.add(mode);
  try {
    const r = await api('api/prompts/' + mode + '_preset.txt');
    if (!state.promptDrafts[mode] && r.text) applyPromptTemplate(mode, null, r.text);
  } catch (e) {
    if (mode === 'edit' && state.mode === mode) toast('预设提示词加载失败');
  } finally {
    loadingDefaultPrompts.delete(mode);
  }
}

function updateModeTabs() {
  $$('button[data-mode]').forEach(button => {
    const active = state.view === 'workbench' && button.dataset.mode === state.mode;
    button.classList.toggle('on', active);
    button.setAttribute('aria-pressed', String(active));
  });
}

function setMode(mode, usePresetDefault = true) {
  const changed = state.mode !== mode;
  const previousReferences = referenceDraftMode();
  if (changed) {
    if (state.mode && modePromptInput(state.mode).value !== (state.promptDrafts[state.mode]?.text ?? '')) {
      savePromptInput(state.mode);
    }
    state.mode = mode;
    if (previousReferences !== referenceDraftMode()) {
      $('#compose-negative').value = localStorage.getItem(referenceNegativeKey()) || '';
      for (const kind of ['identity', 'pose']) previousMaterials[kind] = null;
    }
    modePromptInput(mode).value = state.promptDrafts[mode]?.text ?? '';
    pendingModePreset = usePresetDefault ? defaultModePresets[mode] : null;
    applyDefaultModePreset();
  }
  try { localStorage.setItem('studio.draft.mode', mode); } catch (e) { /* 忽略 */ }
  updateModeTabs();
  $('#panel-edit').hidden = mode !== 'edit';
  $('#panel-faceswap').hidden = mode !== 'faceswap';
  $('#panel-compose').hidden = mode !== 'compose' && mode !== 'smart_pose';
  $('#panel-i2v').hidden = mode !== 'i2v';
  updateNowPayControls();
  $('#prompt-common').hidden = mode === 'faceswap';
  $('#compose-scene-settings').hidden = mode !== 'compose';
  $('#compose-negative-field').hidden = mode !== 'compose' && mode !== 'smart_pose';
  const smart = mode === 'smart_pose';
  $('#smart-outfit-material').hidden = !smart;
  $('#compose-image3-material').hidden = mode !== 'compose';
  $$('#panel-compose .compose-generic-action').forEach(button => { button.hidden = smart; });
  for (const [slot, neutral, specialized] of [['identity', '图1', '人物照片'], ['pose', '图2', '姿势参考图']]) {
    const title = $('#compose-' + slot + '-title');
    title.firstElementChild.textContent = smart ? specialized : neutral;
    title.lastElementChild.textContent = smart ? '必选' : '可选';
    $('#' + `compose-${slot}-actions`).setAttribute('aria-label', (smart ? specialized : neutral) + '操作');
    $('#' + `compose-${slot}-preview-actions`).setAttribute('aria-label', (smart ? specialized : neutral) + '预览操作');
  }
  $('#compose-note strong').textContent = smart ? '智能姿势说明' : '自由组合说明';
  $('#compose-note p').textContent = smart ? '选择人物照片和姿势参考图，系统会根据参考图和姿势库标注组装提示词。' : '图1、图2、图3都可选；用途用提示词说明，也可以只用文字生成。';
  if (mode === 'compose') renderComposeOptions();
  $('#prompt-label').textContent = '提示词';
  $('#prompt').placeholder = {
    edit: '描述想更换的服装，例如白色连衣裙、运动套装或黑色外套……',
    i2v: '描述人物动作、镜头移动或画面变化……',
    smart_pose: '选择头像和姿势后自动填入，可直接编辑。',
  }[mode] || '描述服装、场景、体型、光影、画面风格……';
  $('#faceswap-options').hidden = mode !== 'faceswap';
  $('#i2v-options').hidden = mode !== 'i2v';
  $('#recent-video-section').hidden = mode !== 'i2v';
  const resultTitle = $('#result-title');
  resultTitle.closest('.result').classList.toggle('video-result', mode === 'i2v');
  resultTitle.querySelector('use').setAttribute('href', mode === 'i2v' ? '#studio-video' : '#studio-image');
  resultTitle.querySelector('span').textContent = mode === 'i2v' ? '生成视频结果' : '生成结果';
  $('#image-presets').hidden = mode === 'i2v';
  $('#video-presets').hidden = mode !== 'i2v';
  $('#adv-image-settings').hidden = mode === 'i2v';
  if (mode === 'edit' || mode === 'faceswap') loadDefaultPrompt(mode);
  if (mode === 'faceswap') renderFaceswapIdentity();
  if (mode === 'compose' || smart) renderPicks();
  lastUploadKind = null;
  updateHint();
  renderQuickPrompts();
  if (changed) {
    closeRecentModal();
    resetProgress();
    showWorkbenchResult();
    renderRecentForMode();
    refreshWorkbenchActivity();
  }
}
$$('button[data-mode]').forEach(b => b.addEventListener('click', () => {
  const fromOtherView = state.view !== 'workbench';
  if (fromOtherView) showView('workbench');
  if (fromOtherView || (state.mode !== b.dataset.mode && b.closest('.studio-sidebar'))) window.scrollTo(0, 0);
  setMode(b.dataset.mode);
}));

/* ---------- 选择卡片 ---------- */
const MATERIAL_SUGGESTION_COUNT = 5;
function pickSuggestions(kind) {
  const pool = (kind === 'identity' ? state.portraits : state.poses).slice();
  const out = [];
  while (out.length < MATERIAL_SUGGESTION_COUNT && pool.length) {
    out.push(pool.splice(Math.floor(Math.random() * pool.length), 1)[0]);
  }
  if (kind === 'identity') state.identitySuggest = out;
  else state.poseSuggest = out;
}
function ensureLibraryFor(kind) {
  if (kind === 'identity') {
    if (state.portraits.length || state.portraitsLoading || state.portraitsFailed) return;
    state.portraitsLoading = true;
    loadPortraits().finally(() => {
      state.portraitsLoading = false;
      if (!state.portraits.length) {
        state.portraitsFailed = true;
        if (state.mode === 'faceswap') renderFaceswapIdentity();
        return;
      }
      state.identitySuggest = [];
      renderPick('identity');
      if (state.mode === 'faceswap') renderFaceswapIdentity();
    });
  } else {
    if (state.poses.length || state.posesLoading || state.posesFailed) return;
    state.posesLoading = true;
    loadPoses().finally(() => {
      state.posesLoading = false;
      if (!state.poses.length) { state.posesFailed = true; renderPick('pose'); return; }
      state.poseSuggest = [];
      renderPick('pose');
    });
  }
}
const poseViewOrder = ['正面', '侧面', '斜侧', '俯视', '仰视', '背面'];

function poseAngleOptions() {
  const current = state.pose;
  if (state.mode !== 'smart_pose' || current?.type !== 'ref' || current.library !== 'pose') return [];
  const selected = state.poses.find(pose => pose.name === current.name);
  if (!selected?.family || !selected?.code) return [];
  const views = new Map([[selected.view, selected]]);
  for (const pose of state.poses) {
    if (pose.family === selected.family && pose.code === selected.code &&
        pose.view && pose.view !== '未标注' && !views.has(pose.view)) views.set(pose.view, pose);
  }
  const rank = view => poseViewOrder.includes(view) ? poseViewOrder.indexOf(view) : poseViewOrder.length;
  return [...views.values()].sort((first, second) => rank(first.view) - rank(second.view));
}

function renderPoseAngles() {
  const options = poseAngleOptions();
  const index = options.findIndex(pose => pose.name === state.pose?.name);
  $('#pose-angle-switcher').hidden = options.length < 2 || index < 0;
  if (index >= 0) $('#pose-angle-current').textContent =
    (options[index].view || '未标注') + ' · ' + (index + 1) + ' / ' + options.length;
}

for (const [button, step] of [['#pose-angle-prev', -1], ['#pose-angle-next', 1]]) {
  $(button).addEventListener('click', () => {
    const options = poseAngleOptions();
    const index = options.findIndex(pose => pose.name === state.pose?.name);
    if (options.length < 2 || index < 0) return;
    const next = options[(index + step + options.length) % options.length];
    saveMaterialSelection('pose', draftRef('pose', next), { samePose: true });
    renderPicks();
  });
}

function renderPick(kind) {
  const prefix = 'compose-' + kind;
  const current = state[kind];
  renderMaterialSlot(prefix, current);
  const isIdentity = kind === 'identity';
  if (!isIdentity) renderPoseAngles();
  const library = isIdentity ? state.portraits : state.poses;
  $('#' + prefix + '-suggestions').hidden = state.mode !== 'smart_pose' || !library.length;
  if (!library.length) {
    ensureLibraryFor(kind);
    return;
  }
  if (!isIdentity && !adultUnlocked) {
    $('#' + prefix + '-suggestions').hidden = true;
    return;
  }
  if (state.mode !== 'smart_pose') return;
  const key = isIdentity ? 'identitySuggest' : 'poseSuggest';
  if (!state[key].length) pickSuggestions(kind);
  const list = $('#' + prefix + '-suggest-list');
  list.innerHTML = state[key].map((ref, index) => {
    const active = current?.type === 'ref' && current.name === ref.name;
    const label = isIdentity || !ref.view ? ref.label : ref.label + ' · ' + ref.view;
    const thumbRoute = isIdentity ? 'ref_portrait_thumb' : 'ref_pose_thumb';
    return '<button type="button" class="fs-sug' + (active ? ' on' : '') + '" data-sug="' + index +
      '" aria-pressed="' + Boolean(active) + '" title="' + esc(label) + '">' +
      '<img class="nsfw-media" loading="lazy" src="api/' + thumbRoute + '/' +
      encodeURIComponent(ref.name) + '" alt="' + esc(label) + '"></button>';
  }).join('');
  list.querySelectorAll('[data-sug]').forEach(button => {
    button.onclick = () => {
      const ref = state[key][Number(button.dataset.sug)];
      if (!ref) return;
      if (isIdentity) setIdentityRef(ref);
      else setPoseRef({ ...ref, label: ref.label + (ref.view ? ' · ' + ref.view : '') });
      renderPicks();
    };
  });
}
function pickFaceswapSuggestions() {
  const pool = state.portraits.slice();
  const out = [];
  while (out.length < MATERIAL_SUGGESTION_COUNT && pool.length) {
    out.push(pool.splice(Math.floor(Math.random() * pool.length), 1)[0]);
  }
  state.faceswapSuggest = out;
}
function renderFaceswapIdentity() {
  if (state.mode !== 'faceswap') return;
  renderMaterialSlot('fs-identity', state.fsIdentity);
  $('#fs-identity').hidden = !state.portraits.length;
  if (!state.portraits.length) {
    ensureLibraryFor('identity');
    return;
  }
  if (!state.faceswapSuggest.length) pickFaceswapSuggestions();
  const current = state.fsIdentity;
  const list = $('#fs-suggest-list');
  list.innerHTML = state.faceswapSuggest.map((p, i) => {
    const active = current?.type === 'ref' && current.name === p.name;
    return '<button type="button" class="fs-sug' + (active ? ' on' : '') + '" data-sug="' + i +
      '" aria-pressed="' + Boolean(active) + '" title="' + esc(p.label) + '">' +
      '<img class="nsfw-media" loading="lazy" src="api/ref_portrait_thumb/' +
      encodeURIComponent(p.name) + '" alt="' + esc(p.label) + '"></button>';
  }).join('');
  list.querySelectorAll('[data-sug]').forEach(button => {
    button.onclick = () => {
      const portrait = state.faceswapSuggest[Number(button.dataset.sug)];
      if (portrait) { setFsIdentityRef(portrait); renderPicks(); }
    };
  });
}
function renderPicks() { renderPick('identity'); renderPick('pose'); renderFaceswapIdentity(); updateHint(); }

const previousMaterials = { identity: null, pose: null, fsIdentity: null };

function referenceDraftMode() {
  return state.mode === 'smart_pose' ? 'smart_pose' : 'compose';
}

function materialDraftKey(kind, mode = referenceDraftMode()) {
  return mode === 'smart_pose' && ['identity', 'pose'].includes(kind) ? 'smartPose.' + kind : kind;
}

function saveMaterialSelection(kind, material, { samePose = false } = {}) {
  if (kind === 'editOutfit1' && state.mode === 'edit' && state.promptDrafts.edit?.costumeImage) {
    setEditCostumePrompt('');
  }
  if (kind === 'pose' && state.mode === 'smart_pose' && material && !samePose) {
    const previous = state.pose;
    const same = previous === material ||
      (previous?.type === 'ref' && material.type === 'ref' && previous.name === material.name);
    const draft = state.promptDrafts.smart_pose;
    if (!same && (previous || draft?.generated)) {
      savePromptDraft('smart_pose', { ...draft, text: $('#prompt').value, resetForPose: true });
    }
  }
  const clearSmartCostume = kind === 'smartOutfitImage' && state.mode === 'smart_pose' &&
    state[kind] && currentSmartOutfit().costumePrompt;
  state[kind] = material;
  if (clearSmartCostume) saveSmartOutfit({});
  const key = materialDraftKey(kind);
  if (material?.file) idbPut(key, material.file, material.mask ?? null, material.libraryRef ?? null);
  else idbDel(key);
  saveDraftRefs();
}

function replaceMaterialSelection(kind, material) {
  const current = state[kind];
  const sameReference = current?.type === 'ref' && material.type === 'ref' && current.name === material.name;
  if (Object.hasOwn(previousMaterials, kind) && current && !sameReference) previousMaterials[kind] = current;
  saveMaterialSelection(kind, material);
}

function setIdentityRef(p) {
  replaceMaterialSelection('identity', draftRef('identity', p));
}
function setFsIdentityRef(p) {
  replaceMaterialSelection('fsIdentity', draftRef('fsIdentity', p));
}
function setPoseRef(p) {
  replaceMaterialSelection('pose', draftRef('pose', p));
}
/* ---------- 草稿持久化 ---------- */
let draftDB = null;
function openDraftDB() {
  return new Promise((resolve, reject) => {
    if (draftDB) return resolve(draftDB);
    if (!('indexedDB' in window)) return reject(new Error('no indexedDB'));
    const req = indexedDB.open('studio-drafts', 1);
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains('files')) req.result.createObjectStore('files');
    };
    req.onsuccess = () => { draftDB = req.result; resolve(draftDB); };
    req.onerror = () => reject(req.error);
  });
}
async function idbPut(key, file, mask = null, libraryRef = null) {
  try {
    const db = await openDraftDB();
    await new Promise((res, rej) => {
      const tx = db.transaction('files', 'readwrite');
      tx.objectStore('files').put({ blob: file, name: file.name, type: file.type, at: Date.now(), mask, libraryRef }, key);
      tx.oncomplete = res;
      tx.onerror = () => rej(tx.error);
    });
  } catch (e) { /* 忽略 */ }
}
async function idbGet(key) {
  try {
    const db = await openDraftDB();
    return await new Promise((res, rej) => {
      const tx = db.transaction('files', 'readonly');
      const rq = tx.objectStore('files').get(key);
      rq.onsuccess = () => res(rq.result || null);
      rq.onerror = () => rej(rq.error);
    });
  } catch (e) { return null; }
}
async function idbDel(key) {
  try {
    const db = await openDraftDB();
    await new Promise((res, rej) => {
      const tx = db.transaction('files', 'readwrite');
      tx.objectStore('files').delete(key);
      tx.oncomplete = res;
      tx.onerror = () => rej(tx.error);
    });
  } catch (e) { /* 忽略 */ }
}
function saveDraftRefs() {
  try {
    const pack = (s) => s && s.type === 'ref'
      ? { type: 'ref', name: s.name, label: s.label, category: s.category || '',
          hair: s.hair || '', hairstyle: s.hairstyle || '', view: s.view || '', library: s.library,
          people: s.people, pose_prompt: s.pose_prompt, scene_prompt: s.scene_prompt, outfit_prompt: s.outfit_prompt }
      : null;
    const { compose, smart_pose: smart } = state.referenceDrafts;
    localStorage.setItem('studio.draft.refs', JSON.stringify({
      identity: pack(compose.identity), pose: pack(compose.pose), fsIdentity: pack(state.fsIdentity),
      smartPose: { identity: pack(smart.identity), pose: pack(smart.pose) },
    }));
  } catch (e) { /* 忽略 */ }
}
function modePromptInput(mode) {
  return $(mode === 'faceswap' ? '#fs-prompt' : '#prompt');
}

function promptDraftKey(mode) {
  return 'studio.draft.prompt.' + mode;
}

function savePromptDraft(mode, draft) {
  state.promptDrafts[mode] = draft;
  try { localStorage.setItem(promptDraftKey(mode), JSON.stringify(draft)); } catch (e) { /* 忽略 */ }
}

function savePromptInput(mode) {
  const text = modePromptInput(mode).value;
  const draft = state.promptDrafts[mode];
  const template = draft?.template || null;
  if (mode === 'smart_pose') { savePromptDraft(mode, { ...draft, text, template }); return; }
  if (mode === 'edit' && draft?.costumeLine && text.split('\n').includes(draft.costumeLine)) {
    savePromptDraft(mode, { text, template, costumeLine: draft.costumeLine, costumeImage: draft.costumeImage, costumePrompt: draft.costumePrompt });
    return;
  }
  const options = mode === 'compose' ? splitComposeOptions(text).options : {};
  savePromptDraft(mode, { text, template, ...options });
}

const composeScenes = {
  seaside: ['海边', 'blurred blue ocean horizon, pale sand underfoot, bright open sky, bright natural daylight'],
  classroom: ['教室', 'in a realistic classroom, wooden desks and chairs, blackboard in the background, soft natural daylight from windows, quiet school atmosphere'],
  bedroom: ['卧室', 'in a realistic bedroom, white rumpled bed sheets and soft pillows, warm bedside lamp light casting gentle shadows, intimate private atmosphere, natural indoor lighting with soft falloff'],
  office: ['办公室', 'in a modern office, desk with computer and monitor in the background, soft overhead lighting, clean professional indoor environment'],
  supermarket: ['超市', 'in a supermarket aisle, shelves stocked with products in the background, bright even retail lighting, casual everyday shopping atmosphere'],
};

const composeOutfits = {
  casual: ['休闲穿搭', 'wearing a plain white T-shirt, straight-leg jeans, and white sneakers'],
  sportswear: ['运动装', 'wearing a lightweight track jacket, matching track pants, and running shoes'],
  workwear: ['通勤装', 'wearing a tailored blazer, a light button-up shirt, straight-leg trousers, and loafers'],
  dress: ['连衣裙', 'wearing a solid-color midi dress with a softly draped skirt'],
  denim: ['牛仔穿搭', 'wearing a light blue denim jacket, a plain T-shirt, and dark straight-leg jeans'],
  sheer_sleepwear: ['半透明睡衣', 'wearing semi-transparent sleepwear made of lightweight sheer fabric'],
  lace_underwear: ['蕾丝内衣', 'wearing lace underwear with a delicate floral lace pattern'],
  no_clothing: ['无衣物', 'unclothed'],
};

const adjustableUnderwear = ['普通内裤', '蕾丝内裤', '丁字裤'];
function currentSmartOutfit() {
  return state.promptDrafts.smart_pose?.outfitChoices || {};
}

function saveSmartOutfit(choices) {
  const draft = state.promptDrafts.smart_pose;
  savePromptDraft('smart_pose', { ...draft, text: $('#prompt').value, outfitChoices: choices });
  if (state.identity && state.pose) syncSmartPosePrompt(['outfit']);
  updateHint();
}

function smartOutfitText(choices) {
  if (choices.costumePrompt) return choices.costumePrompt;
  const adjustable = choices.adjustable && adjustableUnderwear.includes(choices.bottom) ? '（可掀开）' : '';
  const split = [choices.top && '上身' + choices.top, choices.bottom && '下身' + choices.bottom + adjustable];
  const clothing = choices.fit === 'onepiece' ? [choices.onepiece] : split;
  return [...clothing, choices.hosiery, choices.shoes, ...(choices.accessories || [])].filter(Boolean).join('，');
}

const smartCostumes = [
  ['海军蓝通勤', '海军蓝修身西装外套，白色翻领衬衫，炭灰色长裤，黑色乐福鞋。'],
  ['奶油色针织休闲', '奶油色绞花针织毛衣，蓝色直筒牛仔裤，白色运动鞋。'],
  ['橄榄绿户外', '橄榄绿轻便夹克，灰色圆领 T 恤，米色工装长裤，棕色短靴。'],
  ['深青色连衣裙', '深青色中长连衣裙，裙摆自然垂坠，搭配奶油色平底鞋。'],
  ['驼色大衣秋冬搭配', '驼色大衣，酒红色高领毛衣，炭灰色长裤，深色踝靴。'],
  ['灰蓝运动套装', '灰蓝色拉链运动外套，同色束脚运动裤，白色跑鞋。'],
];
const smartCostumeDrawer = $('#smart-costume-drawer');
const smartCostumeDialog = $('#smart-costume-detail');
const costumeCategories = ['通勤', '休闲', '户外', '裙装', '秋冬', '运动'];
const costumeSheets = {
  upper: 'static/costume_sheets/upper.jpg',
  underwear: 'static/costume_sheets/underwear.jpg',
  dresses: 'static/costume_sheets/dresses.jpg',
  leg: 'static/costume_sheets/leg.jpg',
  styles: 'static/costume_sheets/styles.jpg',
  accessories: 'static/costume_sheets/accessories.jpg',
};
const costumeKinds = smartCostumes.map(() => 'style');
function addCostumeExamples(kind, category, sheet, entries) {
  for (const [cell, label, prompt = label] of entries) {
    smartCostumes.push([label, prompt, null, cell === null ? null : [costumeSheets[sheet], cell], cell === null]);
    costumeKinds.push(kind);
    costumeCategories.push(category);
  }
}
addCostumeExamples('part', '上身', 'upper', [
  [null, '无内衣裸上身'], [0, 'T恤 / 短袖'], [1, '白衬衫'], [2, '格子衬衫'], [3, '宽松衬衫'],
  [4, '细吊带'], [5, '丝绸吊带'], [6, '蕾丝吊带'], [7, '毛衣'], [8, '针织上衣'], [9, '高领毛衣'],
  [10, '蕾丝上衣'], [11, '透视上衣'], [12, '抹胸'], [13, '敞开式开衫'], [14, '敞开式外套'], [15, '黑色短款上衣'],
]);
addCostumeExamples('part', '上身', 'underwear', [
  [0, '普通内衣'], [1, '蕾丝 bralette'], [2, '运动内衣'], [3, '半罩杯内衣'], [4, '无肩带内衣'],
]);
addCostumeExamples('part', '下身', 'underwear', [
  [null, '无下装'], [null, '无内裤，裸露下身'], [5, '普通内裤', '下身穿普通内裤，可掀开'],
  [6, '蕾丝内裤', '下身穿蕾丝内裤，可掀开'], [7, '丁字裤', '下身穿丁字裤，可掀开'],
  [8, '牛仔短裙'], [9, '百褶裙'], [10, '包臀裙'], [11, '格子短裙'], [12, 'A字裙'],
  [13, '网球裙'], [14, '皮质短裙'], [15, '丝绸短裙'],
]);
addCostumeExamples('part', '下身', 'dresses', [[0, '牛仔短裤'], [1, '热裤'], [2, '超短裙 / 迷你裙']]);
addCostumeExamples('part', '连体', 'dresses', [
  [3, '短款连衣裙'], [4, '吊带裙'], [5, '蕾丝吊带裙'], [6, '宽松衬衫裙'], [7, '毛衣裙'],
  [8, '连体衣'], [9, '工装连体裤'], [10, '短款旗袍'], [11, '连体睡衣'], [12, '睡裙'],
]);
addCostumeExamples('part', '丝袜与袜子', 'leg', [
  [null, '无丝袜'], [0, '黑色过膝丝袜'], [1, '黑色连裤丝袜'], [2, '半透黑色丝袜'], [3, '白色过膝丝袜'],
  [4, '过膝白袜'], [5, '吊带袜'], [6, '渔网袜'], [7, '肉色丝袜'], [8, '过膝袜'],
  [9, '中筒袜'], [10, '蕾丝花边丝袜'],
]);
addCostumeExamples('part', '鞋子', 'leg', [
  [null, '赤脚'], [11, '高跟鞋'], [12, '运动鞋'], [13, '玛丽珍鞋'], [14, '靴子'], [15, '拖鞋'],
]);
addCostumeExamples('part', '配饰', 'accessories', [
  [0, '眼罩'], [1, '面具'], [2, '项圈 / Choker'], [3, '长手套'], [4, '蕾丝手套'],
  [5, '发带'], [6, '蝴蝶结'], [7, '发卡'], [8, '眼镜'], [9, '项链'], [10, '耳环'],
]);
for (const [category, entries] of [
  ['清纯学生风', [[0, '白衬衫与格子裙', '白衬衫，格子短裙，白色丝袜'], [1, '吊带与百褶裙', '细吊带上衣，百褶裙，过膝白袜']]],
  ['性感纯欲风', [[13, '蕾丝上衣与迷你裙', '蕾丝 bralette，敞开的黑色开衫，超短裙，黑丝，无内裤'], [2, '蕾丝吊带裙与吊带袜', '蕾丝吊带裙，黑色吊带袜']]],
  ['日常休闲风', [[3, '白T恤与牛仔短裙', '白色短袖 T 恤，牛仔短裙，无丝袜'], [4, '宽松衬衫裙', '淡蓝色宽松衬衫裙']]],
  ['暗黑酷女孩风', [[5, '黑色短上衣与皮裙', '黑色短款上衣，皮质短裙，渔网袜'], [6, '黑色连体衣', '黑色连体衣，黑色连裤丝袜']]],
  ['运动活力风', [[7, '运动内衣与网球裙', '运动内衣，网球裙，白色中筒袜'], [null, '运动上衣（无下装）', '蓝色运动上衣，无下装']]],
  ['居家软妹风', [[8, '毛衣裙与白丝', '灰色毛衣裙，白色丝袜'], [9, '粉色睡裙', '粉色睡裙，无丝袜'], [10, '针织上衣与短裤', '奶油色针织上衣，居家短裤']]],
  ['制服诱惑风', [[11, '白衬衫与黑丝吊带袜', '解开几颗纽扣的白衬衫，短裙，黑丝吊带袜'], [12, '短款旗袍与黑丝', '红色短款旗袍，黑色丝袜']]],
]) addCostumeExamples('style', category, 'styles', entries);
const builtinCostumeCount = smartCostumes.length;
const savedCostumeFiles = new WeakSet();
let costumeSuggestions = [];
let costumeSaveBusy = false;
let costumesRequest = null;
let costumeCategory = '';
let costumeKind = 'part';
const costumeAttributeNames = { color: '颜色', style: '风格', material: '材质', season: '季节' };
const costumeFacetRules = {
  color: [
    ['白色', /白色|白衬衫|白\s*t|白丝|白袜|\bwhite\b/i, '#ffffff'],
    ['黑色', /黑色|黑丝|黑袜|\bblack\b/i, '#34303d'],
    ['灰色', /灰色|炭灰|\bgr[ae]y\b/i, '#aaa5b2'],
    ['粉色', /粉色|粉红|\bpink\b/i, '#f3a9c7'],
    ['红色', /红色|酒红|\bred\b|burgundy/i, '#dc4a59'],
    ['黄色', /黄色|\byellow\b/i, '#eccb58'],
    ['绿色', /绿色|橄榄绿|\bgreen\b/i, '#73a66b'],
    ['蓝色', /蓝色|海军蓝|灰蓝|\bblue\b|\bnavy\b/i, '#5e8fd2'],
    ['紫色', /紫色|\bpurple\b|lavender/i, '#ad7bda'],
    ['棕色', /棕色|驼色|褐色|\bbrown\b|\btan\b/i, '#a37a58'],
    ['米色', /米色|奶油色|\bbeige\b|\bcream\b/i, '#dfd2ba'],
    ['金色', /金色|\bgold\b/i, '#c7a345'], ['银色', /银色|\bsilver\b/i, '#bdc2ce'],
    ['肤色', /肤色|肉色/, '#e2b9a3'],
  ],
  style: [
    ['通勤', /通勤|商务|\boffice\b|\bbusiness\b/i],
    ['休闲', /休闲|日常|\bcasual\b/i],
    ['运动', /运动|\bsport\w*|activewear/i],
    ['学院', /学生|校园|学院|\bschool\b/i],
    ['居家', /居家|睡衣|睡裙|loungewear/i],
    ['户外', /户外|outdoor/i],
    ['复古', /复古|vintage|retro/i],
    ['简约', /简约|极简|minimal/i],
    ['国风', /国风|中式|旗袍|汉服/],
  ],
  material: [
    ['棉质', /棉|\bcotton\b/i], ['牛仔', /牛仔|\bdenim\b/i],
    ['丝绸', /丝绸|真丝|\bsilk\b/i], ['针织', /针织|绞花|\bknit\w*/i],
    ['蕾丝', /蕾丝|\blace\b/i], ['皮革', /皮质|皮革|\bleather\b/i],
    ['亚麻', /亚麻|\blinen\b/i], ['羊毛', /羊毛|\bwool\b/i],
  ],
  season: [
    ['春季', /春季|春装|春款|\bspring\b/i], ['夏季', /夏季|夏装|夏款|\bsummer\b/i],
    ['秋季', /秋季|秋装|秋款|\bautumn\b|\bfall\b/i], ['冬季', /冬季|冬装|冬款|\bwinter\b/i],
  ],
};
const costumeFacetFilters = { color: '', style: '', material: '', season: '' };

// 内置服装默认标注（对照 sprite 原图与文案逐项校对；服务端 metadata.json 有改动时会被覆盖）。
const builtinCostumeAttributes = {
  'builtin-0': { color: ['蓝色', '白色', '灰色', '黑色'], style: ['通勤', '简约'], material: ['羊毛', '棉质', '皮革'], season: ['春季', '秋季'] },
  'builtin-1': { color: ['米色', '蓝色', '白色'], style: ['休闲', '简约'], material: ['针织', '牛仔', '皮革'], season: ['春季', '秋季', '冬季'] },
  'builtin-2': { color: ['绿色', '灰色', '米色', '棕色'], style: ['户外', '休闲'], material: ['棉质', '皮革'], season: ['春季', '秋季'] },
  'builtin-3': { color: ['绿色', '蓝色', '米色'], style: ['通勤', '简约'], material: ['丝绸', '棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-4': { color: ['棕色', '红色', '灰色', '黑色'], style: ['通勤', '复古'], material: ['羊毛', '针织', '皮革'], season: ['秋季', '冬季'] },
  'builtin-5': { color: ['蓝色', '灰色', '白色'], style: ['运动', '休闲'], material: ['棉质'], season: ['春季', '秋季'] },
  'builtin-6': { color: [], style: ['居家', '性感'], material: [], season: ['夏季'] },
  'builtin-7': { color: ['白色'], style: ['休闲', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-8': { color: ['白色'], style: ['通勤', '学院', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-9': { color: ['红色', '黑色'], style: ['休闲', '学院', '复古'], material: ['棉质'], season: ['春季', '秋季'] },
  'builtin-10': { color: ['蓝色'], style: ['通勤', '休闲', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-11': { color: ['粉色'], style: ['休闲', '居家', '简约'], material: ['棉质'], season: ['夏季'] },
  'builtin-12': { color: ['蓝色'], style: ['居家', '简约'], material: ['丝绸'], season: ['夏季'] },
  'builtin-13': { color: ['红色'], style: ['居家', '性感'], material: ['蕾丝', '丝绸'], season: ['夏季'] },
  'builtin-14': { color: ['米色'], style: ['休闲', '居家'], material: ['羊毛', '针织'], season: ['秋季', '冬季'] },
  'builtin-15': { color: ['绿色'], style: ['休闲', '简约'], material: ['针织'], season: ['春季', '夏季', '秋季'] },
  'builtin-16': { color: ['黑色'], style: ['通勤', '简约'], material: ['羊毛', '针织'], season: ['秋季', '冬季'] },
  'builtin-17': { color: ['白色', '米色'], style: ['复古', '通勤'], material: ['蕾丝'], season: ['春季', '秋季'] },
  'builtin-18': { color: ['黑色'], style: ['性感', '通勤'], material: ['网纱'], season: ['春季', '夏季', '秋季'] },
  'builtin-19': { color: ['黑色'], style: ['休闲', '性感', '简约'], material: ['棉质', '针织'], season: ['夏季'] },
  'builtin-20': { color: ['棕色'], style: ['通勤', '休闲', '居家'], material: ['针织', '羊毛'], season: ['春季', '秋季', '冬季'] },
  'builtin-21': { color: ['蓝色'], style: ['休闲', '户外', '复古'], material: ['牛仔'], season: ['春季', '秋季'] },
  'builtin-22': { color: ['黑色'], style: ['休闲', '运动', '街头'], material: ['棉质', '针织'], season: ['夏季'] },
  'builtin-23': { color: ['蓝色'], style: ['居家', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-24': { color: ['红色'], style: ['居家', '性感'], material: ['蕾丝'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-25': { color: ['紫色'], style: ['运动', '休闲'], material: ['棉质'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-26': { color: ['肤色'], style: ['居家', '性感'], material: ['丝绸'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-27': { color: ['米色'], style: ['简约', '性感'], material: ['棉质'], season: ['夏季'] },
  'builtin-28': { color: [], style: ['居家', '性感'], material: [], season: ['夏季'] },
  'builtin-29': { color: [], style: ['居家', '性感'], material: [], season: ['夏季'] },
  'builtin-30': { color: ['黑色'], style: ['居家', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-31': { color: ['红色'], style: ['居家', '性感'], material: ['蕾丝'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-32': { color: ['黑色'], style: ['性感', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-33': { color: ['蓝色'], style: ['休闲'], material: ['牛仔'], season: ['春季', '夏季', '秋季'] },
  'builtin-34': { color: ['米色'], style: ['学院', '休闲'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-35': { color: ['黑色'], style: ['通勤', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-36': { color: ['红色', '黑色'], style: ['学院', '复古'], material: ['棉质'], season: ['春季', '秋季'] },
  'builtin-37': { color: ['棕色'], style: ['通勤', '学院', '简约'], material: ['羊毛'], season: ['春季', '秋季', '冬季'] },
  'builtin-38': { color: ['白色', '蓝色'], style: ['运动', '学院'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-39': { color: ['黑色'], style: ['街头', '复古', '性感'], material: ['皮革'], season: ['春季', '秋季', '冬季'] },
  'builtin-40': { color: ['米色'], style: ['通勤', '简约'], material: ['丝绸'], season: ['春季', '夏季', '秋季'] },
  'builtin-41': { color: ['蓝色'], style: ['休闲', '户外'], material: ['牛仔'], season: ['夏季'] },
  'builtin-42': { color: ['黑色', '白色'], style: ['运动', '休闲', '居家'], material: ['棉质'], season: ['夏季'] },
  'builtin-43': { color: ['黑色'], style: ['休闲', '性感', '简约'], material: ['棉质'], season: ['夏季'] },
  'builtin-44': { color: ['蓝色'], style: ['学院', '休闲', '复古'], material: ['棉质'], season: ['春季', '夏季'] },
  'builtin-45': { color: ['米色'], style: ['居家', '性感', '简约'], material: ['丝绸'], season: ['夏季'] },
  'builtin-46': { color: ['银色', '灰色'], style: ['居家', '性感'], material: ['丝绸', '蕾丝'], season: ['夏季'] },
  'builtin-47': { color: ['蓝色'], style: ['通勤', '休闲', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-48': { color: ['棕色', '米色'], style: ['居家', '休闲', '简约'], material: ['针织', '羊毛'], season: ['秋季', '冬季'] },
  'builtin-49': { color: ['黑色'], style: ['通勤', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-50': { color: ['绿色'], style: ['户外', '休闲', '复古'], material: ['棉质'], season: ['春季', '秋季'] },
  'builtin-51': { color: ['红色', '金色'], style: ['国风', '复古', '性感'], material: ['丝绸'], season: ['春季', '夏季', '秋季'] },
  'builtin-52': { color: ['蓝色'], style: ['居家'], material: ['棉质'], season: ['春季', '秋季', '冬季'] },
  'builtin-53': { color: ['白色'], style: ['居家', '复古'], material: ['棉质'], season: ['春季', '秋季'] },
  'builtin-54': { color: [], style: ['休闲', '简约'], material: [], season: ['夏季'] },
  'builtin-55': { color: ['黑色'], style: ['学院', '性感'], material: ['丝绸', '蕾丝'], season: ['春季', '秋季'] },
  'builtin-56': { color: ['黑色'], style: ['通勤', '简约'], material: ['丝绸'], season: ['春季', '秋季', '冬季'] },
  'builtin-57': { color: ['黑色'], style: ['通勤', '性感'], material: ['丝绸'], season: ['春季', '秋季'] },
  'builtin-58': { color: ['白色'], style: ['学院', '复古'], material: ['丝绸', '蕾丝'], season: ['春季', '秋季'] },
  'builtin-59': { color: ['白色'], style: ['学院', '运动', '休闲'], material: ['棉质'], season: ['春季', '秋季', '冬季'] },
  'builtin-60': { color: ['黑色'], style: ['性感', '复古'], material: ['丝绸', '蕾丝'], season: ['春季', '秋季'] },
  'builtin-61': { color: ['黑色'], style: ['街头', '性感', '复古'], material: ['网纱'], season: ['春季', '夏季', '秋季'] },
  'builtin-62': { color: ['肤色'], style: ['通勤', '简约'], material: ['丝绸'], season: ['春季', '夏季', '秋季'] },
  'builtin-63': { color: ['灰色'], style: ['学院', '休闲', '居家'], material: ['棉质', '针织'], season: ['秋季', '冬季'] },
  'builtin-64': { color: ['紫色'], style: ['休闲', '运动', '学院'], material: ['棉质', '针织'], season: ['春季', '秋季'] },
  'builtin-65': { color: ['黑色'], style: ['性感', '复古'], material: ['丝绸', '蕾丝'], season: ['春季', '秋季'] },
  'builtin-66': { color: [], style: ['居家', '休闲'], material: [], season: ['夏季'] },
  'builtin-67': { color: ['黑色'], style: ['通勤', '性感', '简约'], material: ['皮革'], season: ['春季', '夏季', '秋季'] },
  'builtin-68': { color: ['白色'], style: ['运动', '休闲', '户外', '学院'], material: ['皮革'], season: ['春季', '夏季', '秋季'] },
  'builtin-69': { color: ['黑色'], style: ['学院', '复古'], material: ['皮革'], season: ['春季', '秋季'] },
  'builtin-70': { color: ['棕色'], style: ['户外', '复古', '通勤'], material: ['皮革'], season: ['秋季', '冬季'] },
  'builtin-71': { color: ['米色'], style: ['居家'], material: ['羊毛'], season: ['秋季', '冬季'] },
  'builtin-72': { color: ['粉色'], style: ['居家'], material: ['丝绸'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-73': { color: ['黑色'], style: ['复古', '性感'], material: ['蕾丝'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-74': { color: ['黑色', '金色'], style: ['街头', '复古', '性感'], material: ['丝绸', '金属'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-75': { color: ['黑色'], style: ['复古', '性感'], material: ['丝绸'], season: ['春季', '秋季', '冬季'] },
  'builtin-76': { color: ['白色', '米色'], style: ['复古', '学院'], material: ['蕾丝'], season: ['春季', '夏季', '秋季'] },
  'builtin-77': { color: ['蓝色'], style: ['学院', '通勤', '复古'], material: ['丝绸'], season: ['春季', '秋季', '冬季'] },
  'builtin-78': { color: ['红色'], style: ['学院', '复古'], material: ['丝绸'], season: ['春季', '秋季', '冬季'] },
  'builtin-79': { color: ['棕色'], style: ['休闲', '居家', '简约'], material: ['树脂'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-80': { color: ['黑色'], style: ['学院', '通勤', '休闲'], material: ['树脂'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-81': { color: ['白色', '金色'], style: ['通勤', '复古'], material: ['珍珠', '金属'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-82': { color: ['金色'], style: ['通勤', '休闲', '街头'], material: ['金属'], season: ['春季', '夏季', '秋季', '冬季'] },
  'builtin-83': { color: ['白色', '红色', '黑色'], style: ['学院'], material: ['棉质', '丝绸'], season: ['春季', '秋季'] },
  'builtin-84': { color: ['白色', '粉色'], style: ['学院', '休闲'], material: ['棉质'], season: ['春季', '夏季'] },
  'builtin-85': { color: ['白色', '黑色'], style: ['性感', '街头'], material: ['蕾丝', '针织', '丝绸'], season: ['春季', '秋季'] },
  'builtin-86': { color: ['米色', '黑色'], style: ['性感', '居家'], material: ['丝绸', '蕾丝'], season: ['春季', '夏季', '秋季'] },
  'builtin-87': { color: ['白色', '蓝色'], style: ['休闲', '简约'], material: ['棉质', '牛仔'], season: ['夏季'] },
  'builtin-88': { color: ['蓝色'], style: ['休闲', '通勤', '简约'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-89': { color: ['黑色'], style: ['街头', '复古', '性感'], material: ['棉质', '皮革', '网纱'], season: ['春季', '夏季', '秋季'] },
  'builtin-90': { color: ['黑色'], style: ['通勤', '性感', '简约'], material: ['棉质', '丝绸'], season: ['春季', '秋季'] },
  'builtin-91': { color: ['白色', '蓝色'], style: ['运动', '学院'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-92': { color: ['蓝色'], style: ['运动', '居家'], material: ['棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-93': { color: ['灰色', '白色'], style: ['居家', '休闲', '简约'], material: ['针织', '羊毛', '丝绸'], season: ['秋季', '冬季'] },
  'builtin-94': { color: ['粉色'], style: ['居家', '性感'], material: ['丝绸', '蕾丝'], season: ['夏季'] },
  'builtin-95': { color: ['米色'], style: ['居家', '休闲'], material: ['针织', '棉质'], season: ['春季', '夏季', '秋季'] },
  'builtin-96': { color: ['白色', '黑色'], style: ['通勤', '性感'], material: ['棉质', '丝绸', '蕾丝'], season: ['春季', '秋季'] },
  'builtin-97': { color: ['红色', '黑色', '金色'], style: ['国风', '复古', '性感'], material: ['丝绸'], season: ['春季', '秋季'] },
};

function costumeFacetTags(text) {
  return Object.fromEntries(Object.entries(costumeFacetRules).map(([key, rules]) => {
    const values = rules.filter(([, pattern]) => pattern.test(text)).map(([label]) => label);
    return [key, values.length ? values : ['未标注']];
  }));
}

function costumeFacetValues(index) {
  const [name, prompt] = costumeDetails(index);
  const id = costumeId(index);
  const outfit = savedOutfits.get(id);
  const fallback = costumeFacetTags([name, prompt, costumeCategories[index], ...(outfit?.tags || []), outfit?.notes || ''].filter(Boolean).join(' '));
  const attributes = { ...builtinCostumeAttributes[id], ...outfit?.attributes, ...costumeMetadata[id]?.attributes };
  return Object.fromEntries(Object.entries(fallback).map(([key, values]) =>
    [key, Array.isArray(attributes[key]) ? (attributes[key].length ? attributes[key] : ['未标注']) : values]));
}

function renderCostumeFacetControls() {
  const values = smartCostumes.flatMap((_, index) =>
    (adultUnlocked || !costumeIsAdult(index)) &&
    libraryItemVisible('costume', costumeId(index), costumeAccess(index).library_scope, costumeAccess(index).is_mine) &&
    (costumeKinds[index] === costumeKind || (costumeKind === 'part' && costumeKinds[index] === 'personal'))
      ? [costumeFacetValues(index)] : []);
  for (const [key, name] of [['style', '风格'], ['material', '材质'], ['season', '季节']]) {
    const options = new Set(values.flatMap(row => row[key]));
    if (costumeFacetFilters[key] && !options.has(costumeFacetFilters[key])) costumeFacetFilters[key] = '';
    const select = $('#costume-' + key);
    select.replaceChildren(new Option('全部' + name, ''), ...[...options].sort((a, b) => a.localeCompare(b, 'zh')).map(value => new Option(value, value)));
    select.value = costumeFacetFilters[key];
  }
  const availableColors = new Set(values.flatMap(row => row.color));
  if (costumeFacetFilters.color && !availableColors.has(costumeFacetFilters.color)) costumeFacetFilters.color = '';
  const colors = $('#costume-colors');
  colors.replaceChildren();
  const palette = costumeFacetRules.color.filter(([label]) => availableColors.has(label)).map(([label, , swatch]) => [label, swatch]);
  const otherColors = [...availableColors].filter(label => !palette.some(([color]) => color === label));
  for (const [label, swatch] of [['全部', ''], ...palette, ...otherColors.map(label => [label, ''])]) {
    const value = label === '全部' ? '' : label;
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.color = value;
    button.setAttribute('aria-label', label + (value ? '服装' : '颜色'));
    button.setAttribute('aria-pressed', String(costumeFacetFilters.color === value));
    button.title = label;
    if (swatch) { button.className = 'costume-color-dot'; button.style.setProperty('--swatch', swatch); }
    else button.textContent = label;
    button.onclick = () => {
      costumeFacetFilters.color = value;
      renderCostumeCatalog();
      [...colors.children].find(item => item.dataset.color === value)?.focus();
    };
    colors.append(button);
  }
}
for (const key of ['style', 'material', 'season']) {
  $('#costume-' + key).addEventListener('change', event => {
    costumeFacetFilters[key] = event.target.value;
    renderCostumeCatalog();
  });
}
let savedOutfits = new Map();
let costumeFromCatalog = false;
let costumeCatalogMarker = null;
let costumeTarget = 'smart_pose';
let composeCostumeSlot = null;
let costumeMetadata = {};
let activeCostume = null;

function costumeId(index, costume = smartCostumes[index]) {
  return costume[2]?.split('/').at(-1).replace(/\.webp$/, '') || 'builtin-' + index;
}

function costumeAccess(index) {
  const id = costumeId(index);
  const meta = savedOutfits.get(id) || costumeMetadata[id] || {};
  const scope = index < builtinCostumeCount ? 'public' : (meta.library_scope || 'personal');
  return { library_scope: scope, is_mine: scope === 'personal' && meta.is_mine === true,
    can_edit: currentUser?.role === 'admin' || (scope === 'personal' && meta.can_edit === true) };
}
function costumeDetails(index) {
  const costume = smartCostumes[index];
  const id = costumeId(index, costume);
  const outfit = savedOutfits.get(id);
  if (outfit) return [costume[0], combinedOutfitPrompt(outfit.items), ...costume.slice(2)];
  const metadata = costumeMetadata[id];
  return metadata ? [metadata.label ?? costume[0], metadata.prompt ?? costume[1], ...costume.slice(2)] : costume;
}

function costumeIndex(id) {
  return smartCostumes.findIndex((costume, index) => costumeId(index, costume) === id);
}

const ADULT_COSTUME_RE = /无内衣|裸|透视|蕾丝|无下装|无内裤|裸露|丁字裤|吊带袜|渔网|半罩杯|无肩带|性感|诱惑|纯欲|超短|热裤|迷你|睡裙|睡衣|抹胸|吊带|内衣|内裤|bralette|连体衣|敞开/;
function costumeIsAdult(index) {
  const [name, prompt] = costumeDetails(index);
  const category = costumeCategories[index] || '';
  return /性感纯欲风|制服诱惑风|暗黑酷女孩风/.test(category)
    || ADULT_COSTUME_RE.test(`${name || ''} ${prompt || ''}`);
}

function combinedOutfitPrompt(items) {
  return items.map(id => {
    const index = costumeIndex(id);
    if (!['part', 'personal'].includes(costumeKinds[index])) return '';
    return (costumeMetadata[id]?.prompt ?? smartCostumes[index][1]).trim();
  }).filter(Boolean).join('\n');
}

function showCostumeEditor(editing) {
  $('#smart-costume-editor').hidden = $('#smart-costume-editor-actions').hidden = !editing;
  $('#smart-costume-info').hidden = $('#smart-costume-detail-actions').hidden = $('#smart-costume-picture').hidden = editing;
  $('#smart-costume-back').setAttribute('aria-label', editing ? '取消编辑' : '关闭服装详情');
  if (editing) smartCostumeDialog.querySelector('.pd-scroll').scrollTop = 0;
}
function cancelCostumeEdit() {
  showCostumeEditor(false);
  $('#smart-costume-edit').focus({ preventScroll: true });
}

const costumeSheetImages = new Map();
const costumeCropCache = new Map();
const costumeZoomUrls = new Map();
function preloadCostumeSheets() {
  for (const [key, src] of Object.entries(costumeSheets)) {
    if (costumeSheetImages.has(key)) continue;
    const image = new Image();
    image.decoding = 'async';
    image.src = src;
    costumeSheetImages.set(key, image);
  }
}
function costumeCropUrl(sheetSrc, cell) {
  if (!costumeSheetImages.size) preloadCostumeSheets();
  const key = Object.keys(costumeSheets).find(name => costumeSheets[name] === sheetSrc);
  const cacheKey = (key || 'sheet') + '|' + cell;
  if (costumeCropCache.has(cacheKey)) return costumeCropCache.get(cacheKey);
  const image = key ? costumeSheetImages.get(key) : null;
  if (!image || !image.complete || !image.naturalWidth) return sheetSrc;
  const cols = 4, rows = 4;
  const w = Math.floor(image.naturalWidth / cols);
  const h = Math.floor(image.naturalHeight / rows);
  if (!w || !h) return sheetSrc;
  const canvas = document.createElement('canvas');
  canvas.width = w; canvas.height = h;
  canvas.getContext('2d').drawImage(
    image, (cell % cols) * w, Math.floor(cell / cols) * h, w, h, 0, 0, w, h);
  let url = sheetSrc;
  try { url = canvas.toDataURL('image/jpeg', 0.92); } catch (e) { /* 保留整张拼图兜底 */ }
  if (url !== sheetSrc) costumeCropCache.set(cacheKey, url);
  return url;
}
function costumeImageUrl(index) {
  const costume = costumeDetails(index);
  if (!costume) return '';
  const [, , customImage, sheet, textOnly] = costume;
  if (textOnly) return '';
  if (customImage) return customImage;
  if (!sheet) return '';
  const key = index + '|' + sheet[1];
  if (!costumeZoomUrls.has(key)) {
    const url = costumeCropUrl(sheet[0], sheet[1]);
    if (url !== sheet[0]) costumeZoomUrls.set(key, url);
    return url;
  }
  return costumeZoomUrls.get(key);
}
function costumeZoomGallery(activeIndex) {
  const tiles = $$('#costume-grid .tile[data-costume-id]');
  const entries = [];
  const seen = new Set();
  for (const tile of tiles) {
    const index = costumeIndex(tile.dataset.costumeId);
    if (index < 0) continue;
    const url = costumeImageUrl(index);
    if (!url || seen.has(url)) continue;
    seen.add(url);
    const name = costumeDetails(index)?.[0] || tile.querySelector('b')?.textContent || '';
    entries.push({ url, thumb: url, cap: name + ' · 穿搭示例', index });
  }
  const current = entries.findIndex(entry => entry.index === activeIndex);
  return { list: entries, index: current >= 0 ? current : 0 };
}
setTimeout(() => {
  if (window.requestIdleCallback) requestIdleCallback(preloadCostumeSheets, { timeout: 3000 });
  else preloadCostumeSheets();
}, 1200);

function zoomCostumePhoto() {
  const costume = activeCostume?.costume;
  if (!costume) return;
  const [name, , customImage, , textOnly] = costume;
  if (textOnly) return;
  const caption = name + ' · 穿搭示例';
  if (activeCostume.index < 0) {
    if (customImage) openLbRefImage(customImage, caption);
    return;
  }
  const url = costumeImageUrl(activeCostume.index);
  if (!url) return;
  const gallery = costumeZoomGallery(activeCostume.index);
  openLbRefImage(url, caption, gallery.list, gallery.index);
}

function paintCostumeDetails() {
  const { index, costume, category } = activeCostume;
  const [name, prompt, customImage, sheet, textOnly] = costume;
  const preview = $('#smart-costume-photo');
  $('#smart-costume-preview').classList.toggle('is-text-only', Boolean(textOnly));
  positionCostumePhoto(preview, index, costume);
  const canZoom = !textOnly && Boolean(customImage || sheet);
  preview.tabIndex = canZoom ? 0 : -1;
  preview.setAttribute('role', canZoom ? 'button' : 'img');
  preview.onclick = canZoom ? zoomCostumePhoto : null;
  preview.onkeydown = canZoom ? event => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); zoomCostumePhoto(); }
  } : null;
  preview.setAttribute('aria-label', name + '穿搭示例' + (canZoom ? '，点击放大' : ''));
  $('#smart-costume-name').textContent = name;
  $('#smart-costume-category').textContent = category + (textOnly ? ' · 文字提示' : '');
  const outfit = savedOutfits.get(activeCostume.id);
  $('#smart-costume-prompt').textContent = prompt || '未填写服装描述';
  $('#costume-attributes-form').hidden = true;
  const summary = $('#costume-attributes-summary');
  summary.replaceChildren();
  summary.hidden = index < 0;
  if (index >= 0) {
    const attributes = costumeFacetValues(index);
    for (const [key, label] of Object.entries(costumeAttributeNames)) {
      const term = document.createElement('dt');
      term.textContent = label;
      const value = document.createElement('dd');
      value.textContent = attributes[key].join('、');
      summary.append(term, value);
    }
  }
  const notes = outfit ? [...outfit.tags, outfit.notes].filter(Boolean).join('\n') : '';
  $('#smart-costume-outfit-info').hidden = !notes;
  $('#smart-costume-outfit-notes').textContent = notes;
  const canEdit = Boolean(activeCostume.slot) || (index >= 0 && costumeAccess(index).can_edit);
  $('#costume-attributes-edit').hidden = index < 0 || !canEdit;
  $('#smart-costume-edit').hidden = !canEdit || Boolean(outfit && !activeCostume.slot);
  $('#smart-costume-edit-label').textContent = activeCostume.slot ? '编辑提示词' : '编辑信息';
  $('#smart-costume-edit-outfit').hidden = !canEdit || !outfit || !costumeFromCatalog;
  $('#smart-costume-apply').hidden = Boolean(activeCostume.slot);
  $('#smart-costume-apply-label').textContent = textOnly ? '应用提示词' : '应用服装';
  const missingComposeImage = textOnly && !costumeFromCatalog && costumeTarget === 'compose';
  if (missingComposeImage) $('#smart-costume-apply-label').textContent = '此素材没有参考图';
  $('#smart-costume-apply').disabled = Boolean(missingComposeImage || (textOnly && !prompt));
  showCostumeEditor(false);
}

function parseCostumeAttributeInput(value) {
  return [...new Set(value.split(/[，,、;；\n]+/).map(item => item.trim()).filter(item => item && item !== '未标注'))].slice(0, 8);
}
$('#costume-attributes-edit').addEventListener('click', () => {
  if (!activeCostume || activeCostume.index < 0) return;
  const attributes = costumeFacetValues(activeCostume.index);
  for (const key of Object.keys(costumeAttributeNames)) {
    $('#costume-attribute-' + key).value = attributes[key].filter(value => value !== '未标注').join('、');
  }
  $('#costume-attributes-status').textContent = '多个标签请用顿号或逗号分隔；无法确认的属性可留空。';
  $('#costume-attributes-summary').hidden = true;
  $('#smart-costume-info').hidden = true;
  $('#smart-costume-detail-actions').hidden = true;
  $('#costume-attributes-form').hidden = false;
  $('#smart-costume-back').setAttribute('aria-label', '取消编辑标注');
  $('#costume-attribute-color').focus();
});
$('#costume-attributes-cancel').addEventListener('click', paintCostumeDetails);
$('#costume-attributes-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!activeCostume || activeCostume.index < 0) return;
  const fieldset = $('#costume-attributes-form fieldset');
  if (fieldset.disabled) return;
  const attributes = Object.fromEntries(Object.keys(costumeAttributeNames).map(key =>
    [key, parseCostumeAttributeInput($('#costume-attribute-' + key).value)]));
  fieldset.disabled = true;
  $('#costume-attributes-status').textContent = '正在保存…';
  try {
    const result = await api('api/ref_costumes/attributes', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: activeCostume.id, attributes }),
    });
    costumeMetadata[activeCostume.id] = result;
    renderCostumeCatalog();
    renderCostumeSuggestions();
    paintCostumeDetails();
    toast('服装标注已保存');
    $('#costume-attributes-edit').focus({ preventScroll: true });
  } catch (error) {
    $('#costume-attributes-status').textContent = '保存失败：' + error.message;
  } finally {
    fieldset.disabled = false;
  }
});

function openCostumeReferenceDetail(slot, material, trigger) {
  if (smartCostumeDialog.open) return;
  const draft = state.promptDrafts.edit;
  const prompt = slot === 'smartOutfitImage' ? currentSmartOutfit().costumePrompt
    : draft?.costumeImage && (draft.costumePrompt ?? draft.costumeLine?.replace(/^换装要求：/, ''));
  costumeFromCatalog = false;
  activeCostume = {
    index: -1, id: material.libraryRef?.name, slot, trigger,
    costume: [material.libraryRef?.label || '服装参考图', prompt || '', material.fullUrl || material.url],
    category: '当前服装参考图',
  };
  paintCostumeDetails();
  smartCostumeDialog.showModal();
  smartCostumeDialog.querySelector(".pd-scroll").scrollTop = 0;
}

const libraryFavorites = new Set();
const libraryScope = { avatar: 'all', pose: 'all', costume: 'all', prompt: 'all' };
const libraryFavoriteOnly = { avatar: false, pose: false, costume: false, prompt: false };
let libraryFavoritesReady = false;
const libraryFavoriteKey = (kind, key) => JSON.stringify([kind, key]);
const libraryItemVisible = (kind, key, scope = 'public', mine = false) =>
  (libraryScope[kind] === 'all' || (libraryScope[kind] === scope && (scope !== 'personal' || mine))) &&
  (!libraryFavoriteOnly[kind] || libraryFavorites.has(libraryFavoriteKey(kind, key)));

function refreshLibraryCards() {
  renderAvatarTabs();
  renderPortraits($('#avatar-search').value);
  if (state.poseSource === 'vnccs') renderVnccsPoses($('#pose-search').value);
  else { renderPoseTabs(); renderPosesScr($('#pose-search').value); }
  renderCostumeCatalog();
  renderPromptTabs();
  renderPrompts($('#prompt-search').value);
}

async function loadLibraryFavorites() {
  const userId = currentUser?.id;
  libraryFavoritesReady = false;
  libraryFavorites.clear();
  try {
    const result = await api('api/library/favorites');
    if (currentUser?.id !== userId) return;
    result.favorites.forEach(item => libraryFavorites.add(libraryFavoriteKey(item.kind, item.item_key)));
    libraryFavoritesReady = true;
    refreshLibraryCards();
  } catch (error) { toast('素材收藏加载失败，请刷新重试', 'warn'); }
}

function addLibraryCardActions(card, kind, key, actions) {
  const token = libraryFavoriteKey(kind, key);
  const heart = document.createElement('button');
  heart.type = 'button';
  heart.className = 'library-heart';
  heart.innerHTML = '<svg class="studio-icon" aria-hidden="true"><use href="#studio-heart"></use></svg>';
  heart.setAttribute('aria-label', '收藏素材');
  heart.setAttribute('aria-pressed', String(libraryFavorites.has(token)));
  heart.disabled = !libraryFavoritesReady;
  heart.onclick = async event => {
    event.stopPropagation();
    const userId = currentUser?.id;
    const saved = !libraryFavorites.has(token);
    heart.disabled = true;
    try {
      await api('api/library/favorites', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind, key, saved }) });
      if (currentUser?.id !== userId) return;
      if (saved) libraryFavorites.add(token); else libraryFavorites.delete(token);
      refreshLibraryCards();
    } catch (error) { heart.disabled = false; toast(error.message, 'warn'); }
  };
  const row = document.createElement('div');
  row.className = 'library-card-actions';
  const scope = document.createElement('span');
  scope.className = 'library-scope-badge';
  scope.textContent = actions.scope === 'personal' ? '个人' : '公共';
  const use = card.querySelector('.use') || document.createElement('button');
  use.type = 'button';
  use.className = 'use';
  use.textContent = kind === 'prompt' ? '应用提示词' : '+ 加入配方';
  use.onclick = async event => {
    event.stopPropagation();
    if (use.disabled) return;
    use.disabled = true;
    try { await actions.apply(); } catch (error) { toast(error.message, 'warn'); }
    finally { use.disabled = false; }
  };
  const menu = document.createElement('details');
  menu.className = 'library-card-menu';
  const summary = document.createElement('summary');
  summary.title = '素材操作';
  summary.setAttribute('aria-label', '素材操作');
  const options = document.createElement('div');
  for (const [label, action] of [['查看详情', actions.detail], ['编辑信息', actions.edit], ['删除素材', actions.remove]]) {
    if (!action) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    if (label === '删除素材') button.className = 'danger';
    button.onclick = async event => {
      event.stopPropagation();
      menu.open = false;
      try { await action(); } catch (error) { toast(error.message, 'warn'); }
    };
    options.append(button);
  }
  menu.addEventListener('click', event => event.stopPropagation());
  menu.addEventListener('toggle', () => {
    if (menu.open) document.querySelectorAll('.library-card-menu[open]').forEach(other => { if (other !== menu) other.open = false; });
  });
  menu.append(summary, options);
  row.append(use, menu);
  card.append(scope, heart, row);
}

function closeCardMenus(except) {
  document.querySelectorAll('.library-card-menu[open], .history-tile-menu[open]').forEach(menu => {
    if (!menu.contains(except)) menu.open = false;
  });
}
document.addEventListener('click', event => closeCardMenus(event.target), true);
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') closeCardMenus(null);
});

function openMaterialRecipe() {
  showView('workbench');
  if (state.mode !== 'compose') setMode('compose');
  window.scrollTo(0, 0);
}

for (const [kind, view] of Object.entries({ avatar: 'avatars', pose: 'poses', costume: 'costumes', prompt: 'prompts' })) {
  const tabs = document.createElement('div');
  tabs.className = 'pd-categories library-favorite-filter';
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', '素材范围');
  for (const [label, mode] of [['全部素材', 'all'], ['公共库', 'public'], ['个人库', 'personal'], ['已收藏', 'favorites']]) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.setAttribute('aria-pressed', String(mode === 'all'));
    button.onclick = () => {
      libraryFavoriteOnly[kind] = mode === 'favorites';
      libraryScope[kind] = mode === 'favorites' ? 'all' : mode;
      state.avatarPage = state.posePage = state.vnccsPage = 1;
      for (const tab of tabs.children) tab.setAttribute('aria-pressed', String(tab === button));
      refreshLibraryCards();
    };
    tabs.append(button);
  }
  const filter = $('#view-' + view + ' .library-catalog-filter');
  const scope = filter.querySelector('.library-scope-group') || document.createElement('div');
  if (!scope.classList.contains('library-scope-group')) {
    scope.className = 'catalog-filter-group library-scope-group';
    scope.innerHTML = '<span class="facet-label">素材范围</span>';
  }
  scope.append(tabs);
  filter.prepend(scope);
  if (view === 'poses') filter.querySelector('.pd-search').after($('#pose-source-tabs'));
}

function positionCostumePhoto(photo, index, costume = smartCostumes[index]) {
  const [, , customImage, sheet, textOnly] = costume;
  photo.hidden = textOnly || false;
  photo.style.backgroundImage = customImage || sheet ? `url("${customImage || sheet[0]}")` : '';
  photo.style.backgroundSize = customImage ? 'contain' : sheet ? '400% 400%' : '';
  photo.style.backgroundPosition = customImage ? 'center' : sheet
    ? (sheet[1] % 4) * 100 / 3 + '% ' + Math.floor(sheet[1] / 4) * 100 / 3 + '%'
    : (index % 3) * 50 + '% ' + Math.floor(index / 3) * 100 + '%';
}

function loadSavedCostumes() {
  if (costumesRequest) return costumesRequest;
  costumesRequest = api('api/ref_costumes', { cache: 'no-store' }).then(result => {
    costumeMetadata = result.metadata || {};
    const saved = (result.costumes || []).filter(item => /^[a-f0-9]{24}\.webp$/.test(item.name));
    const outfits = result.outfits || [];
    savedOutfits = new Map(outfits.map(outfit => [outfit.id, outfit]));
    smartCostumes.splice(builtinCostumeCount, Infinity,
      ...saved.map(item => [item.label, '', 'api/ref_costume_img/' + encodeURIComponent(item.name)]),
      ...outfits.map(outfit => [
        outfit.label, '',
        'api/ref_costume_outfit_img/' + outfit.id + '.webp',
      ]));
    costumeCategories.splice(builtinCostumeCount, Infinity, ...saved.map(() => '个人服装'), ...outfits.map(() => '我的套装'));
    costumeKinds.splice(builtinCostumeCount, Infinity, ...saved.map(() => 'personal'), ...outfits.map(() => 'style'));
    if (costumeCategory && !costumeCategories.includes(costumeCategory)) costumeCategory = '';
    renderCostumeCatalog();
    renderCostumeSuggestions();
  }).catch(() => {}).finally(() => { costumesRequest = null; });
  return costumesRequest;
}

function makeCostumeCard(index) {
  const costume = costumeDetails(index);
  const [name, , , , textOnly] = costume;
  const card = document.createElement('div');
  card.tabIndex = 0;
  card.addEventListener('keydown', event => {
    if (event.target === card && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); card.click(); }
  });
  card.className = 'tile';
  card.dataset.costumeId = costumeId(index, costume);
  const photo = document.createElement('span');
  photo.className = 'costume-photo';
  photo.setAttribute('aria-hidden', 'true');
  positionCostumePhoto(photo, index);
  const label = document.createElement('b');
  label.textContent = name;
  const caption = document.createElement('span');
  caption.className = 'cap';
  const category = document.createElement('span');
  category.textContent = costumeCategories[index];
  caption.append(label, category);
  const facets = document.createElement('span');
  facets.className = 'costume-card-attributes';
  const attributes = costumeFacetValues(index);
  for (const [key, title] of Object.entries(costumeAttributeNames)) {
    const value = document.createElement('span');
    value.className = 'costume-card-attribute' + (attributes[key][0] === '未标注' ? ' is-unmarked' : '');
    value.textContent = `${title} · ${attributes[key].join('、')}`;
    facets.appendChild(value);
  }
  if (textOnly) {
    const placeholder = document.createElement('span');
    placeholder.className = 'costume-photo costume-text-card';
    placeholder.style.backgroundImage = 'url(/static/img/artcat-placeholder.png)';
    placeholder.setAttribute('aria-hidden', 'true');
    card.appendChild(placeholder);
  } else card.appendChild(photo);
  card.appendChild(caption);
  card.appendChild(facets);
  card.addEventListener('click', () => {
    if (smartCostumeDialog.open) return;
    costumeFromCatalog = !costumeCatalogMarker;
    activeCostume = { index, id: costumeId(index, costume), costume, category: costumeCategories[index] };
    paintCostumeDetails();
    smartCostumeDialog.showModal();
    smartCostumeDialog.querySelector(".pd-scroll").scrollTop = 0;
  });
  addLibraryCardActions(card, 'costume', costumeId(index, costume), {
    scope: costumeAccess(index).library_scope,
    detail: () => card.click(),
    apply: async () => {
      if (costumeCatalogMarker) {
        card.click();
        const apply = $('#smart-costume-apply');
        if (apply.disabled) toast('请选择带参考图的服装素材', 'warn');
        else apply.click();
        return;
      }
      if (textOnly && !costume[1]) throw new Error('这件服装暂无可用的参考图或提示词');
      const file = textOnly ? null : await costumeFile(index, photo, costume);
      if (state.view !== 'costumes') return;
      applyCatalogCostume(costume, costumeId(index, costume), file);
    },
    edit: costumeAccess(index).can_edit ? () => { card.click(); (savedOutfits.has(costumeId(index, costume)) ? $('#smart-costume-edit-outfit') : $('#smart-costume-edit')).click(); } : null,
  });
  return card;
}

function renderCostumeCatalog() {
  // 切到个人/公共库时，若当前分类已无可见素材，回到「全部」避免停在空列表。
  if (costumeCategory && !smartCostumes.some((_, index) =>
    costumeCategories[index] === costumeCategory
    && (costumeKinds[index] === costumeKind || (costumeKind === 'part' && costumeKinds[index] === 'personal'))
    && libraryItemVisible('costume', costumeId(index), costumeAccess(index).library_scope, costumeAccess(index).is_mine))) {
    costumeCategory = '';
  }
  renderCostumeFacetControls();
  const grid = $('#costume-grid');
  const query = $('#costume-search').value.trim().toLowerCase();
  const matches = smartCostumes.map((_, index) => {
    const [name, prompt] = costumeDetails(index);
    return { name, prompt, index };
  })
    .filter(({ name, prompt, index }) => libraryItemVisible('costume', costumeId(index), costumeAccess(index).library_scope, costumeAccess(index).is_mine) && (adultUnlocked || !costumeIsAdult(index)) &&
      (costumeKinds[index] === costumeKind || (costumeKind === 'part' && costumeKinds[index] === 'personal')) &&
      (!costumeCategory || costumeCategories[index] === costumeCategory)
      && Object.entries(costumeFacetFilters).every(([key, value]) => !value || costumeFacetValues(index)[key].includes(value))
      && [name, prompt, costumeCategories[index], ...(savedOutfits.get(costumeId(index))?.tags || [])]
        .join(' ').toLowerCase().includes(query));
  grid.replaceChildren(...matches.map(({ index }) => makeCostumeCard(index)));
  $('#costume-total').textContent = `${matches.length.toLocaleString()} 个素材`;
  if (!matches.length) grid.innerHTML = '<div class="empty">暂无匹配服装</div>';
  renderCostumeTabs();
}

function renderCostumeTabs() {
  const tabs = $('#costume-tabs');
  tabs.replaceChildren();
  const visibleCategories = costumeCategories.filter((_, index) => (adultUnlocked || !costumeIsAdult(index))
    && libraryItemVisible('costume', costumeId(index), costumeAccess(index).library_scope, costumeAccess(index).is_mine)
    && (costumeKinds[index] === costumeKind || (costumeKind === 'part' && costumeKinds[index] === 'personal')));
  for (const value of ['', ...new Set(visibleCategories)]) {
    const button = document.createElement('button');
    button.type = 'button';
    const count = value ? visibleCategories.filter(category => category === value).length : visibleCategories.length;
    button.textContent = (value || '全部') + ' (' + count + ')';
    button.dataset.category = value;
    button.setAttribute('aria-pressed', String(value === costumeCategory));
    button.addEventListener('click', () => {
      costumeCategory = value;
      renderCostumeCatalog();
      $$('#costume-tabs button').find(tab => tab.dataset.category === value)?.focus();
    });
    tabs.appendChild(button);
  }
}
$$('#costume-kinds button').forEach(button => button.addEventListener('click', () => {
  costumeKind = button.dataset.costumeKind;
  costumeCategory = '';
  $$('#costume-kinds button').forEach(option => option.setAttribute('aria-pressed', String(option === button)));
  renderCostumeCatalog();
}));
$('#costume-search').addEventListener('input', renderCostumeCatalog);
renderCostumeCatalog();

function openCostumePicker(mode, slot = null) {
  if (smartCostumeDrawer.open) return;
  costumeTarget = mode;
  composeCostumeSlot = mode === 'compose' ? slot : null;
  costumeFromCatalog = false;
  const catalog = $('#view-costumes');
  costumeCatalogMarker = document.createComment('costume catalog position');
  catalog.before(costumeCatalogMarker);
  $('#smart-costume-list').appendChild(catalog);
  catalog.hidden = false;
  $('#smart-costume-destination').hidden = false;
  $('#smart-costume-destination strong').textContent = mode === 'compose'
    ? ({ identity: '图1', pose: '图2', composeImage3: '图3' }[slot]) : '服装参考图';
  smartCostumeDrawer.showModal();
  $('#smart-costume-title').focus();
  loadSavedCostumes();
}
$('#smart-costume-open').addEventListener('click', () => openCostumePicker('smart_pose'));
$('#edit-costume-open').addEventListener('click', () => openCostumePicker('edit'));
for (const [number, slot] of [[1, 'identity'], [2, 'pose'], [3, 'composeImage3']]) {
  $('#compose-image' + number + '-costumes').addEventListener('click', () => openCostumePicker('compose', slot));
}
smartCostumeDrawer.addEventListener('close', () => {
  if (!costumeCatalogMarker) return;
  const catalog = $('#view-costumes');
  costumeCatalogMarker.replaceWith(catalog);
  costumeCatalogMarker = null;
  catalog.hidden = state.view !== 'costumes';
});
function closeCostumeDrawer() {
  smartCostumeDrawer.close();
}
$('#smart-costume-close').addEventListener('click', closeCostumeDrawer);
smartCostumeDrawer.addEventListener('cancel', event => {
  event.preventDefault();
  closeCostumeDrawer();
});
smartCostumeDrawer.addEventListener('click', event => {
  if (event.target !== smartCostumeDrawer) return;
  const rect = smartCostumeDrawer.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
    closeCostumeDrawer();
  }
});
function closeCostumeDetail() {
  if ($('#smart-costume-editor fieldset').disabled || $('#costume-attributes-form fieldset').disabled) return;
  if (!$('#costume-attributes-form').hidden) { paintCostumeDetails(); return; }
  if (!$('#smart-costume-editor').hidden) cancelCostumeEdit();
  else smartCostumeDialog.close();
}
$('#smart-costume-back').addEventListener('click', closeCostumeDetail);
smartCostumeDialog.addEventListener('cancel', event => {
  event.preventDefault();
  closeCostumeDetail();
});
smartCostumeDialog.addEventListener('click', event => {
  if (event.target !== smartCostumeDialog || !$('#smart-costume-editor').hidden) return;
  const rect = smartCostumeDialog.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeCostumeDetail();
});
smartCostumeDialog.addEventListener('close', () => {
  if (smartCostumeDialog.open) return;
  const { id, trigger } = activeCostume || {};
  activeCostume = null;
  if (trigger?.isConnected) trigger.focus();
  if (smartCostumeDrawer.open || state.view === 'costumes') {
    $$('#costume-grid .tile').find(card => card.dataset.costumeId === id)?.focus();
  }
});
$('#smart-costume-edit').addEventListener('click', () => {
  if (!activeCostume) return;
  const { costume: [label, prompt], slot } = activeCostume;
  const name = $('#smart-costume-edit-name');
  const text = $('#smart-costume-edit-prompt');
  name.value = label;
  name.hidden = $('#smart-costume-edit-name-label').hidden = Boolean(slot);
  name.required = !slot;
  text.maxLength = slot ? 4808 : 600;
  text.value = prompt;
  $('#smart-costume-edit-status').textContent = '';
  showCostumeEditor(true);
  (slot ? text : name).focus();
});
$('#smart-costume-edit-cancel').addEventListener('click', cancelCostumeEdit);
$('#smart-costume-editor').addEventListener('submit', async event => {
  event.preventDefault();
  const detail = activeCostume;
  const controls = $('#smart-costume-editor fieldset');
  if (!detail || controls.disabled) return;
  const label = $('#smart-costume-edit-name').value.trim();
  const prompt = $('#smart-costume-edit-prompt').value.trim();
  if (detail.slot) {
    if (detail.slot === 'smartOutfitImage') saveSmartOutfit(prompt ? { costumePrompt: prompt } : {});
    else setEditCostumePrompt(prompt, Boolean(prompt));
    detail.costume[1] = prompt;
    paintCostumeDetails();
    $('#smart-costume-edit').focus();
    toast('已更新当前服装提示词');
    return;
  }
  if (!label || (detail.costume[4] && !prompt)) {
    $('#smart-costume-edit-status').textContent = '请填写名称。文字卡还需要服装提示词。';
    return;
  }
  controls.disabled = true;
  $('#smart-costume-back').disabled = $('#smart-costume-edit-save').disabled = $('#smart-costume-edit-cancel').disabled = true;
  try {
    const result = await api('api/ref_costumes/metadata', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: detail.id, label, prompt }),
    });
    costumeMetadata[detail.id] = result;
    detail.costume = [result.label, result.prompt, ...detail.costume.slice(2)];
    renderCostumeCatalog();
    renderCostumeSuggestions();
    paintCostumeDetails();
    $('#smart-costume-edit').focus();
    toast('已保存服装信息');
  } catch (error) {
    $('#smart-costume-edit-status').textContent = '保存失败：' + error.message;
  } finally {
    controls.disabled = false;
    $('#smart-costume-back').disabled = $('#smart-costume-edit-save').disabled = $('#smart-costume-edit-cancel').disabled = false;
  }
});

async function costumeFile(index, photo, costume = smartCostumes[index]) {
  const [label, , custom, sprite] = costume;
  if (custom) return fetchMaterialFile(custom, label + '.webp');
  const sheet = new Image();
  sheet.src = sprite?.[0] || getComputedStyle(photo).backgroundImage.slice(5, -2);
  await sheet.decode();
  const canvas = document.createElement('canvas');
  const columns = sprite ? 4 : 3, rows = sprite ? 4 : 2, cell = sprite ? sprite[1] : index;
  canvas.width = sheet.naturalWidth / columns;
  canvas.height = sheet.naturalHeight / rows;
  canvas.getContext('2d').drawImage(sheet, cell % columns * canvas.width, Math.floor(cell / columns) * canvas.height,
    canvas.width, canvas.height, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.92));
  if (!blob) throw new Error('无法读取服装参考图');
  return new File([blob], label + '.jpg', { type: blob.type });
}

const outfitBuilder = { id: '', items: [], category: '', previewVersion: 0 };
const outfitSaveDialog = $('#outfit-save-dialog');
const outfitPreview = $('#outfit-preview');
const outfitMaxItems = 8;

function showOutfitBuilder(outfit) {
  outfitBuilder.id = outfit?.id || '';
  outfitBuilder.items = [...(outfit?.items || [])];
  outfitBuilder.category = '';
  $('#outfit-search').value = '';
  $('#outfit-name').value = outfit?.label || '';
  $('#outfit-tags').value = (outfit?.tags || []).join('、');
  $('#outfit-builder-title').textContent = outfit ? '编辑套装' : '创建套装';
  showView('outfit-builder');
  window.scrollTo(0, 0);
  $('#outfit-builder-title').focus();
  renderOutfitBuilder();
  loadSavedCostumes().then(() => {
    if (state.view === 'outfit-builder') renderOutfitBuilder();
  });
}

function outfitPhoto(index) {
  const photo = document.createElement('span');
  photo.className = 'costume-photo';
  photo.setAttribute('aria-hidden', 'true');
  positionCostumePhoto(photo, index);
  return photo;
}

function renderOutfitPalette() {
  const parts = smartCostumes.flatMap((item, index) =>
    !item[4] && ['part', 'personal'].includes(costumeKinds[index]) ? [index] : []);
  const categories = ['', ...new Set(parts.map(index => costumeCategories[index]))];
  const tabs = $('#outfit-categories');
  tabs.replaceChildren(...categories.map(category => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = category || '全部';
    button.setAttribute('aria-pressed', String(category === outfitBuilder.category));
    button.addEventListener('click', () => {
      outfitBuilder.category = category;
      renderOutfitPalette();
      tabs.children[categories.indexOf(category)]?.focus();
    });
    return button;
  }));
  const term = $('#outfit-search').value.trim().toLowerCase();
  const palette = $('#outfit-palette');
  const matching = parts.filter(index => {
    const category = costumeCategories[index];
    const [name, prompt] = costumeDetails(index);
    return (!outfitBuilder.category || category === outfitBuilder.category)
      && [name, prompt, category].join(' ').toLowerCase().includes(term);
  });
  const scroll = palette.scrollTop;
  palette.replaceChildren(...matching.map(index => {
    const id = costumeId(index);
    const active = outfitBuilder.items.includes(id);
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'tile';
    card.dataset.costumeId = id;
    card.setAttribute('aria-pressed', String(active));
    card.disabled = !active && outfitBuilder.items.length >= outfitMaxItems;
    const caption = document.createElement('span');
    caption.className = 'cap';
    const name = document.createElement('b');
    name.textContent = costumeDetails(index)[0];
    const category = document.createElement('span');
    category.textContent = costumeCategories[index];
    caption.append(name, category);
    const check = document.createElement('span');
    check.className = 'outfit-tile-check';
    check.innerHTML = '<svg class="studio-icon" aria-hidden="true"><use href="#studio-check"></use></svg>';
    card.append(outfitPhoto(index), caption, check);
    card.addEventListener('click', () => {
      outfitBuilder.items = active
        ? outfitBuilder.items.filter(item => item !== id)
        : [...outfitBuilder.items, id];
      renderOutfitBuilder();
      palette.querySelector('[data-costume-id="' + id + '"]')?.focus({ preventScroll: true });
    });
    return card;
  }));
  if (!matching.length) palette.innerHTML = '<p class="outfit-muted">暂无匹配单品</p>';
  palette.scrollTop = scroll;
}

function renderOutfitBuilder() {
  renderOutfitPalette();
  const items = outfitBuilder.items;
  const selected = $('#outfit-selected');
  const indexes = items.map(costumeIndex);
  $('#outfit-count').textContent = '已选 ' + items.length + ' / ' + outfitMaxItems + ' 件';
  $('#outfit-clear').disabled = !items.length;
  selected.replaceChildren(...indexes.map((index, position) => {
    const row = document.createElement('div');
    row.className = 'outfit-piece';
    const details = document.createElement('div');
    details.className = 'outfit-piece-details';
    const name = document.createElement('strong');
    name.textContent = index < 0 ? '单品已不可用' : costumeDetails(index)[0];
    const category = document.createElement('span');
    category.className = 'outfit-muted';
    category.textContent = index < 0 ? '' : costumeCategories[index];
    details.append(name, category);
    const actions = document.createElement('div');
    actions.className = 'outfit-piece-actions';
    for (const [offset, description] of [[-1, '上移'], [1, '下移'], [0, '移除']]) {
      const control = document.createElement('button');
      const next = position + offset;
      control.type = 'button';
      control.className = 'outfit-icon-button' + (offset > 0 ? ' outfit-arrow-down' : offset ? '' : ' outfit-remove');
      control.innerHTML = offset ? '<svg class="studio-icon" aria-hidden="true"><use href="#studio-arrow-up"></use></svg>' : '<svg class="studio-icon" aria-hidden="true"><use href="#studio-close"></use></svg>';
      control.title = description;
      control.setAttribute('aria-label', description + name.textContent);
      control.disabled = next < 0 || next >= items.length;
      control.addEventListener('click', () => {
        if (offset) [items[position], items[next]] = [items[next], items[position]];
        else items.splice(position, 1);
        renderOutfitBuilder();
        const overflow = Math.min(next, items.length - 1);
        (selected.children[overflow]?.querySelector('button:last-child') || $('#outfit-search')).focus();
      });
      actions.appendChild(control);
    }
    row.append(index < 0 ? document.createElement('span') : outfitPhoto(index), details, actions);
    return row;
  }));
  if (!items.length) selected.innerHTML = '<p class="outfit-muted">从单品列表选择服装或配饰。</p>';
  drawOutfitPreview(indexes);
}

async function drawOutfitPreview(indexes) {
  const version = ++outfitBuilder.previewVersion;
  const status = $('#outfit-preview-status');
  const save = $('#outfit-open-save');
  save.disabled = true;
  outfitPreview.hidden = true;
  status.hidden = false;
  status.textContent = indexes.length ? '正在准备拼图…' : '选取单品后即可预览拼图';
  if (!indexes.length) return;
  const images = [];
  try {
    if (indexes.includes(-1)) throw new Error('请先移除不可用的单品');
    for (const index of indexes) {
      const costume = costumeDetails(index);
      images.push(await createImageBitmap(await costumeFile(index, null, costume)));
      if (version !== outfitBuilder.previewVersion) return;
    }
    const columns = images.length === 1 ? 1 : images.length > 4 ? 3 : 2;
    const rows = Math.ceil(images.length / columns);
    const cell = 360;
    const gap = 16;
    outfitPreview.width = columns * cell + (columns + 1) * gap;
    outfitPreview.height = rows * cell + (rows + 1) * gap;
    const context = outfitPreview.getContext('2d');
    context.fillStyle = '#eee9f7';
    context.fillRect(0, 0, outfitPreview.width, outfitPreview.height);
    images.forEach((image, index) => {
      const x = gap + index % columns * (cell + gap);
      const y = gap + Math.floor(index / columns) * (cell + gap);
      const scale = Math.min((cell - 20) / image.width, (cell - 20) / image.height);
      const width = image.width * scale;
      const height = image.height * scale;
      context.fillStyle = '#fff';
      context.fillRect(x, y, cell, cell);
      context.drawImage(image, x + (cell - width) / 2, y + (cell - height) / 2, width, height);
    });
    outfitPreview.hidden = false;
    status.hidden = true;
    save.disabled = false;
  } catch (error) {
    if (version === outfitBuilder.previewVersion) status.textContent = error.message || '单品图片读取失败';
  } finally {
    images.forEach(image => image.close());
  }
}

$('#costume-create-outfit').addEventListener('click', () => showOutfitBuilder());
$('#smart-costume-edit-outfit').addEventListener('click', () => {
  const outfit = savedOutfits.get(activeCostume?.id);
  if (!outfit) return;
  smartCostumeDialog.close();
  showOutfitBuilder(outfit);
});
$('#outfit-back').addEventListener('click', () => {
  showView('costumes');
  $('#costume-create-outfit').focus();
});
$('#outfit-search').addEventListener('input', renderOutfitPalette);
$('#outfit-clear').addEventListener('click', () => {
  outfitBuilder.items = [];
  renderOutfitBuilder();
  $('#outfit-search').focus();
});
$('#outfit-open-save').addEventListener('click', () => {
  $('#outfit-save-status').textContent = '';
  const preview = $('#outfit-save-preview');
  const scale = Math.min(460 / outfitPreview.width, 400 / outfitPreview.height);
  preview.width = Math.round(outfitPreview.width * scale);
  preview.height = Math.round(outfitPreview.height * scale);
  preview.getContext('2d').drawImage(outfitPreview, 0, 0, preview.width, preview.height);
  $('#outfit-save-piece-count').textContent = '包含单品（' + outfitBuilder.items.length + '）';
  $('#outfit-save-pieces').replaceChildren(...outfitBuilder.items.map(id => {
    const index = costumeIndex(id);
    const item = document.createElement('li');
    const label = document.createElement('span');
    label.textContent = costumeDetails(index)[0];
    item.append(outfitPhoto(index), label);
    return item;
  }));
  $('#outfit-combined-prompt').value = combinedOutfitPrompt(outfitBuilder.items);
  outfitSaveDialog.showModal();
});
$('#outfit-cancel-save').addEventListener('click', () => outfitSaveDialog.close());
$('#outfit-save-close').addEventListener('click', () => outfitSaveDialog.close());
outfitSaveDialog.addEventListener('cancel', event => {
  if ($('#outfit-save-form fieldset').disabled) event.preventDefault();
});
$('#outfit-save-form').addEventListener('submit', async event => {
  event.preventDefault();
  const controls = $('#outfit-save-form fieldset');
  const status = $('#outfit-save-status');
  if (controls.disabled || $('#outfit-open-save').disabled) return;
  const label = $('#outfit-name').value.trim();
  const tags = [...new Set($('#outfit-tags').value.split(/[,，、]/).map(tag => tag.trim()).filter(Boolean))];
  if (!label || tags.length > 8 || tags.some(tag => tag.length > 20)) {
    status.textContent = '请填写套装名称。最多 8 个标签，每个最多 20 字。';
    return;
  }
  controls.disabled = true;
  status.textContent = '正在保存…';
  $('#outfit-save-close').disabled = true;
  try {
    const preview = await new Promise(resolve => outfitPreview.toBlob(resolve, 'image/webp', 0.92));
    if (!preview) throw new Error('无法导出拼图');
    const form = new FormData();
    form.append('details', JSON.stringify({
      id: outfitBuilder.id, label, tags,
      notes: savedOutfits.get(outfitBuilder.id)?.notes || '', items: outfitBuilder.items,
    }));
    form.append('preview', preview, preview.type === 'image/webp' ? 'outfit.webp' : 'outfit.png');
    await api('api/ref_costumes/outfits', { method: 'POST', body: form });
    if (costumesRequest) await costumesRequest;
    outfitSaveDialog.close();
    $('#costume-search').value = '';
    $('[data-costume-kind="style"]').click();
    showView('costumes');
    await loadSavedCostumes();
    $$('#costume-tabs button').find(tab => tab.dataset.category === '我的套装')?.click();
    toast('套装已保存');
  } catch (error) {
    status.textContent = '保存失败：' + error.message;
  } finally {
    controls.disabled = false;
    $('#outfit-save-close').disabled = false;
  }
});

function setEditCostumePrompt(prompt, costumeImage = false) {
  const input = $('#prompt');
  const draft = state.promptDrafts.edit;
  const lines = input.value.split('\n').filter(text => text !== draft?.costumeLine);
  const costumeLine = prompt ? '换装要求：' + prompt.replace(/\s*\r?\n\s*/g, '；') : null;
  input.value = [lines.join('\n').trimEnd(), costumeLine].filter(Boolean).join('\n');
  savePromptDraft('edit', { ...draft, text: input.value, costumeLine, costumeImage, costumePrompt: costumeImage ? prompt : null });
  updateHint();
}

function applyCostumeReference(mode, file, prompt, id, label) {
  savedCostumeFiles.add(file);
  setUpload(mode === 'edit' ? 'editOutfit1' : 'smartOutfitImage', file, { library: 'costume', name: id, label });
  if (mode === 'smart_pose') saveSmartOutfit(prompt ? { costumePrompt: prompt } : {});
  if (mode === 'edit' && savedOutfits.has(id) && prompt) setEditCostumePrompt(prompt, true);
  renderPreviews();
}

function renderCostumeSuggestions(rotate = false) {
  const options = smartCostumes.flatMap((costume, index) => costumeKinds[index] !== 'part' && !costume[4]
    && (adultUnlocked || !costumeIsAdult(index)) ? [index] : []);
  if (rotate && costumeSuggestions.length) {
    const last = costumeSuggestions.at(-1);
    const shift = options.indexOf(last) + 1;
    options.push(...options.splice(0, shift));
  }
  costumeSuggestions = options.slice(0, MATERIAL_SUGGESTION_COUNT);
  for (const [mode, list] of [['smart_pose', $('#smart-costume-suggestions')], ['edit', $('#edit-costume-suggestions')]]) {
    list.replaceChildren(...costumeSuggestions.map(index => {
      const costume = costumeDetails(index);
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'fs-sug';
      button.title = costume[0];
      button.setAttribute('aria-label', '选用' + costume[0]);
      const photo = document.createElement('span');
      photo.className = 'costume-photo';
      photo.setAttribute('aria-hidden', 'true');
      positionCostumePhoto(photo, index);
      button.appendChild(photo);
      button.addEventListener('click', async () => {
        button.disabled = true;
        try {
          const file = await costumeFile(index, photo, costume);
          if (state.mode === mode) applyCostumeReference(mode, file, costume[1], costumeId(index, costume), costume[0]);
        } catch (error) {
          toast('服装导入失败：' + error.message);
        } finally {
          button.disabled = false;
        }
      });
      return button;
    }));
  }
}

function costumeSaveDisabled(material) {
  return Boolean(costumeSaveBusy || !material || (!material.file && !material.fullUrl)
    || material.libraryRef?.library === 'costume' || material.library === 'costume'
    || savedCostumeFiles.has(material) || (material.file && savedCostumeFiles.has(material.file)));
}

function updateCostumeSave() {
  for (const [button, slot] of [['#smart-costume-save', 'smartOutfitImage'], ['#edit-costume-save', 'editOutfit1']]) {
    const file = state[slot]?.file;
    $(button).disabled = costumeSaveBusy || !file || state[slot]?.libraryRef?.library === 'costume' || savedCostumeFiles.has(file);
  }
  $$('[data-save-lib="costume"]').forEach(button => {
    const material = state[button.dataset.saveKind];
    button.disabled = costumeSaveDisabled(material);
  });
}

async function uploadCostumeToLibrary(file) {
  if (costumesRequest) await costumesRequest;
  const form = new FormData();
  form.append('type', 'costume');
  form.append('file', file);
  await api('api/library/upload', { method: 'POST', body: form });
  await loadSavedCostumes();
}

$('#costume-upload').addEventListener('click', () => $('#costume-upload-file').click());
$('#costume-upload-file').addEventListener('change', async event => {
  const input = event.currentTarget;
  const file = input.files[0];
  input.value = '';
  const button = $('#costume-upload');
  if (!file || button.disabled) return;
  button.disabled = true;
  button.textContent = '上传中…';
  try {
    await uploadCostumeToLibrary(file);
    if (state.view === 'costumes' && costumeCategories.includes('个人服装')) {
      costumeCategory = '个人服装';
      $('#costume-search').value = '';
      renderCostumeCatalog();
    }
    toast('已加入服装库');
  } catch (error) {
    toast('上传服装失败：' + error.message);
  } finally {
    button.disabled = false;
    button.textContent = '＋ 上传服装';
  }
});

for (const [prefix, slot] of [['smart-costume', 'smartOutfitImage'], ['edit-costume', 'editOutfit1']]) {
  $('#' + prefix + '-refresh').addEventListener('click', () => renderCostumeSuggestions(true));
  $('#' + prefix + '-save').addEventListener('click', async () => {
    const file = state[slot]?.file;
    if (!file || costumeSaveBusy || savedCostumeFiles.has(file)) return;
    costumeSaveBusy = true;
    updateCostumeSave();
    try {
      await uploadCostumeToLibrary(file);
      savedCostumeFiles.add(file);
      toast('已加入服装库');
    } catch (error) {
      toast('保存服装失败：' + error.message);
    } finally {
      costumeSaveBusy = false;
      updateCostumeSave();
    }
  });
}

function applyCatalogCostume(costume, id, file) {
  openMaterialRecipe();
  if (costume[4]) {
    const input = modePromptInput('compose');
    const line = costume[1].trim();
    if (!input.value.trimEnd().endsWith(line)) {
      input.value = [input.value.trimEnd(), line].filter(Boolean).join('\n');
      savePromptInput('compose');
      updateHint();
    }
    toast('服装提示词已加入自由组合');
    return;
  }
  savedCostumeFiles.add(file);
  setUpload('composeImage3', file, { library: 'costume', name: id, label: costume[0] });
  renderPreviews();
  toast('服装已加入自由组合 · 图3');
}

$('#smart-costume-apply').addEventListener('click', async event => {
  const detail = activeCostume;
  if (!detail) return;
  const fromCatalog = costumeFromCatalog;
  const { index, costume } = detail;
  const targetMode = fromCatalog ? 'compose' : costumeTarget;
  const targetSlot = composeCostumeSlot;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const textOnly = costume[4];
    const file = textOnly ? null : await costumeFile(index, $('#smart-costume-photo'), costume);
    if (!smartCostumeDialog.open || activeCostume !== detail) return;
    if (fromCatalog) {
      applyCatalogCostume(costume, detail.id, file);
      smartCostumeDialog.close();
      return;
    }
    if (state.mode !== targetMode) return;
    if (targetMode === 'compose') {
      if (textOnly || !['identity', 'pose', 'composeImage3'].includes(targetSlot)) {
        throw new Error('请选择带参考图的服装素材');
      }
      savedCostumeFiles.add(file);
      setUpload(targetSlot, file, { library: 'costume', name: detail.id, label: costume[0] });
      renderPicks();
    } else if (textOnly && targetMode === 'edit') {
      saveMaterialSelection('editOutfit1', null);
      setEditCostumePrompt(costume[1]);
    } else if (textOnly) {
      saveMaterialSelection('smartOutfitImage', null);
      saveSmartOutfit({ costumePrompt: costume[1] });
    } else {
      applyCostumeReference(targetMode, file, costume[1], detail.id, costume[0]);
    }
    renderPreviews();
    smartCostumeDialog.close();
    if (smartCostumeDrawer.open) smartCostumeDrawer.close();
    toast(textOnly ? '已应用服装提示词' : '已应用服装参考图');
  } catch (error) {
    toast('服装导入失败：' + error.message);
  } finally {
    button.disabled = Boolean(costume[4] && ((!fromCatalog && targetMode === 'compose') || !costume[1]));
  }
});
renderCostumeSuggestions();

const composeOptions = [
  { key: 'scene', selector: '#compose-scenes', presets: composeScenes },
  { key: 'outfit', selector: '#compose-outfits', presets: composeOutfits },
];

function splitComposePrompt(text) {
  const marker = /(^|\s)(?:#{1,6}[ \t]+)?(?:(?:\*\*|__)?\[(?:negative(?:[ \t]+prompts?)?|(?:负向|反向|负面)提示词)\][ \t]*[:：]?|(?:\*\*|__)?(?:negative(?:[ \t]+prompts?)?|(?:负向|反向|负面)提示词)(?:\*\*|__)?[ \t]*[:：])(?:\*\*|__)?/i.exec(text);
  const index = marker ? marker.index + marker[1].length : text.length;
  const positive = text.slice(0, index).trimEnd();
  const negativeText = marker ? text.slice(marker.index + marker[0].length).trim() : '';
  return { positive, gap: text.slice(positive.length, index), negative: text.slice(index), negativeText };
}

function referenceNegativeKey(mode = referenceDraftMode()) {
  return mode === 'smart_pose' ? 'studio.draft.smartPoseNegative' : 'studio.draft.composeNegative';
}

function saveComposeNegative(text, mode = referenceDraftMode()) {
  $('#compose-negative').value = text;
  try { localStorage.setItem(referenceNegativeKey(mode), text); } catch (e) { /* 忽略 */ }
}

function splitComposeOptions(text, draft = state.promptDrafts.compose) {
  const options = {};
  for (const { key, presets } of [...composeOptions].reverse()) {
    const saved = draft?.[key];
    if (!saved?.suffix || !Object.hasOwn(presets, saved.id)) continue;
    const sections = splitComposePrompt(text);
    if (!sections.positive.endsWith(saved.suffix)) continue;
    options[key] = saved;
    text = withoutComposeOption(sections, saved);
  }
  return { text, options };
}

function withComposeOption(text, description, id) {
  const { positive, gap, negative } = splitComposePrompt(text);
  const separator = positive ? (/[,.!?;:，。！？；：]$/.test(positive) ? ' ' : ', ') : '';
  const suffix = separator + description;
  const addedGap = negative && !gap ? '\n\n' : '';
  return { text: positive + suffix + gap + addedGap + negative, option: { id, suffix, addedGap } };
}

function withoutComposeOption({ positive, gap, negative }, option) {
  const base = positive.slice(0, -option.suffix.length);
  return base + (!base && gap === option.addedGap ? '' : gap) + negative;
}

function withComposeOptions(text, options) {
  const draft = { text };
  for (const { key, presets } of composeOptions) {
    const id = options[key]?.id;
    if (!id || !Object.hasOwn(presets, id)) continue;
    const result = withComposeOption(draft.text, presets[id][1], id);
    draft.text = result.text;
    draft[key] = result.option;
  }
  return draft;
}

function repairComposeScene(draft) {
  const { scene, text } = draft;
  if (!scene?.suffix || !Object.hasOwn(composeScenes, scene.id)) return draft;
  const active = splitComposeOptions(text, draft);
  if (active.options.scene) {
    if (scene.suffix.endsWith(composeScenes[scene.id][1])) return draft;
    return { ...draft, ...withComposeOptions(active.text, active.options) };
  }
  const sections = splitComposePrompt(text);
  if (!sections.negative.trimEnd().endsWith(scene.suffix)) return draft;
  const end = text.trimEnd().length;
  const base = text.slice(0, end - scene.suffix.length) + text.slice(end);
  const { text: positiveBase, options } = splitComposeOptions(base, draft);
  return { ...draft, ...withComposeOptions(positiveBase, { ...options, scene }) };
}

function renderComposeOptions() {
  const { options } = splitComposeOptions($('#prompt').value);
  for (const { key, selector } of composeOptions) {
    $$(selector + ' button').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset[key] === options[key]?.id));
    });
  }
}

const adultOutfitIds = new Set(['sheer_sleepwear', 'lace_underwear', 'no_clothing']);
for (const { key, selector, presets } of composeOptions) {
  for (const [id, [label]] of Object.entries(presets)) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'mini';
    button.dataset[key] = id;
    if (key === 'outfit' && adultOutfitIds.has(id)) button.dataset.adult = '1';
    button.textContent = label;
    button.setAttribute('aria-pressed', 'false');
    button.onclick = () => {
      const input = $('#prompt');
      const { text, options } = splitComposeOptions(input.value);
      if (options[key]?.id === id) delete options[key];
      else options[key] = { id };
      const next = withComposeOptions(text, options);
      savePromptDraft('compose', { template: state.promptDrafts.compose?.template || null, ...next });
      input.value = next.text;
      renderComposeOptions();
      updateHint();
    };
    $(selector).appendChild(button);
  }
}
let lastUploadKind = null;
function setUpload(kind, file, libraryRef = null, outputRef = null) {
  if (!file) return;
  const url = URL.createObjectURL(file);
  replaceMaterialSelection(kind, { type: 'file', file, url, fullUrl: url, label: file.name, libraryRef, outputRef });
}
async function fetchMaterialFile(url, filename) {
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error('图片读取失败');
    const blob = await r.blob();
    const file = new File([blob], filename, { type: blob.type || 'image/webp' });
    return file;
  } catch (e) { throw new Error('导入失败：' + e.message); }
}

/* 原图 / 目标图上传 */
function bindDrop(drop, input, kind) {
  drop.addEventListener('click', () => { lastUploadKind = kind; input.click(); });
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); setUpload(kind, e.dataTransfer.files[0]); renderPicks(); renderPreviews(); });
  input.addEventListener('change', e => { setUpload(kind, e.target.files[0]); renderPicks(); renderPreviews(); e.target.value = ''; });
}
function bindMaterialSlot(prefix, inputId, kind, caption) {
  const input = $(inputId);
  const preview = $('#' + prefix + '-prev');
  bindDrop($('#' + prefix + '-drop'), input, kind);
  preview.addEventListener('dragover', e => e.preventDefault());
  preview.addEventListener('drop', e => {
    e.preventDefault();
    lastUploadKind = kind;
    setUpload(kind, e.dataTransfer.files[0]);
    renderPicks();
    renderPreviews();
  });
  preview.addEventListener('click', e => {
    const current = state[kind];
    if (!current || e.target.tagName !== 'IMG') return;
    if (kind === 'editOutfit1' || kind === 'smartOutfitImage') {
      openCostumeReferenceDetail(kind, current, e.target);
      return;
    }
    const ref = current.type === 'ref' ? current : current.libraryRef;
    if (ref) {
      openReferenceDetail(ref, e.target, null, current.file ? current.fullUrl : null);
      return;
    }
    openLightbox(current.fullUrl || current.url, current.label || caption);
  });
  $('#' + prefix + '-replace').addEventListener('click', () => {
    lastUploadKind = kind;
    input.click();
  });
}
bindMaterialSlot('edit', '#edit-file', 'source', '人物照片');
bindMaterialSlot('edit-outfit', '#edit-outfit-file', 'editOutfit1', '服装参考图');
bindMaterialSlot('fs-identity', '#fs-file', 'fsIdentity', '人物照片');
bindMaterialSlot('fs-target', '#fs-target', 'target', '目标照片');
bindMaterialSlot('compose-identity', '#compose-id-file', 'identity', '人物头像');
bindMaterialSlot('compose-pose', '#compose-pose-file', 'pose', '人物姿势');
bindMaterialSlot('compose-image3', '#compose-image3-file', 'composeImage3', '图3');
bindMaterialSlot('smart-outfit', '#smart-outfit-file', 'smartOutfitImage', '服装参考图');
bindMaterialSlot('i2v', '#i2v-file', 'i2vImage', '首帧图');
bindMaterialSlot('i2v-end', '#i2v-end-file', 'i2vEndImage', '尾帧图');
for (const [prefix, kind] of [
  ['fs-identity', 'fsIdentity'], ['fs-target', 'target'], ['compose-identity', 'identity'], ['compose-pose', 'pose'],
  ['i2v', 'i2vImage'], ['i2v-end', 'i2vEndImage'],
  ['smart-outfit', 'smartOutfitImage'], ['compose-image3', 'composeImage3'],
  ['edit-outfit', 'editOutfit1'],
]) {
  const slot = $('#' + prefix + '-material');
  slot.addEventListener('pointerdown', () => { lastUploadKind = kind; });
  slot.addEventListener('focusin', () => { lastUploadKind = kind; });
}
for (const [kind, view] of [['identity', 'avatars'], ['pose', 'poses']]) {
  $('#compose-' + kind + '-library').addEventListener('click', () => openMaterialLibrary(view, kind));
  $('#compose-' + kind + '-refresh').addEventListener('click', () => {
    pickSuggestions(kind);
    renderPick(kind);
  });
}
$('#compose-image1-poses').addEventListener('click', () => openMaterialLibrary('poses', 'identity'));
$('#compose-image2-avatars').addEventListener('click', () => openMaterialLibrary('avatars', 'pose'));
$('#compose-image3-avatars').addEventListener('click', () => openMaterialLibrary('avatars', 'composeImage3'));
$('#compose-image3-poses').addEventListener('click', () => openMaterialLibrary('poses', 'composeImage3'));
$('#fs-lib-avatar').addEventListener('click', () => {
  openMaterialLibrary('avatars', 'identity');
});
$('#fs-suggest-refresh').addEventListener('click', () => { pickFaceswapSuggestions(); renderFaceswapIdentity(); });
for (const [button, note, prefix] of [
  ['#edit-note-close', '#edit-note', 'edit'],
  ['#faceswap-note-close', '#faceswap-source-note', 'fs-identity'],
  ['#compose-note-close', '#compose-note', 'compose-identity'],
  ['#i2v-note-close', '#i2v-source-note', 'i2v'],
]) {
  $(button).addEventListener('click', () => {
    $(note).hidden = true;
    const drop = $('#' + prefix + '-drop');
    (drop.hidden ? $('#' + prefix + '-replace') : drop).focus();
  });
}
$('#edit-lib-avatar').addEventListener('click', () => openMaterialLibrary('avatars', 'source'));
$('#edit-lib-pose').addEventListener('click', () => openMaterialLibrary('poses', 'source'));
function minimaxVideoLora(steps) {
  return [3, 4].includes(Number(steps)) ? 'Pruned Turbo LoRA' : 'LightX2V 8 步';
}
function videoModelName(model) {
  return ({ '14b': 'Wan 2.2 14B（官方）', turbowan: 'TurboWan 2.2（试用）', minimax: 'MiniMax H3 · Sulphur‑3（试用）' })[model] || model || '';
}
let minimax544Steps = '4';
const videoPresets = { fast: ['448p', '3'], enhanced: ['544p', '4'] };
function syncVideoPresets() {
  for (const button of $$('[data-video-preset]')) {
    const [size, steps] = videoPresets[button.dataset.videoPreset];
    const active = $('#i2v-size').value === size && $('#i2v-steps').value === steps;
    button.setAttribute('aria-pressed', String(active));
  }
}
for (const button of $$('[data-video-preset]')) {
  button.addEventListener('click', () => {
    const [size, steps] = videoPresets[button.dataset.videoPreset];
    if (size === '544p') minimax544Steps = steps;
    $('#i2v-size').value = size;
    $('#i2v-size').dispatchEvent(new Event('change'));
  });
}
$('#i2v-steps').addEventListener('change', () => {
  if ($('#i2v-size').value === '544p') minimax544Steps = $('#i2v-steps').value;
  syncVideoDuration();
  syncVideoPresets();
});
function syncVideoDuration() {
  const duration = $('#i2v-duration');
  duration.disabled = $('#i2v-steps').value === '8';
  if (duration.disabled) {
    duration.value = '3';
  }
  updateGenerationCreditQuote();
}
$('#i2v-duration').addEventListener('input', syncVideoDuration);
$('#i2v-size').addEventListener('change', () => {
  const preview = $('#i2v-size').value === '448p';
  const steps = $('#i2v-steps');
  const values = preview ? ['3'] : ['4', '8'];
  steps.replaceChildren(...values.map(value => new Option(`${value} 步`, value)));
  steps.value = preview ? '3' : minimax544Steps;
  syncVideoDuration();
  syncVideoPresets();
});
$('#i2v-model').addEventListener('change', () => {
  $('#i2v-size').dispatchEvent(new Event('change'));
});
function bindSeedControl(prefix, storageKey) {
  const mode = $('#' + prefix + '-seed-mode');
  const input = $('#' + prefix + '-seed');
  const field = $('#' + prefix + '-seed-field');
  const update = () => { field.hidden = input.disabled = mode.value !== 'fixed'; };
  const save = () => {
    try { localStorage.setItem(storageKey, JSON.stringify({ mode: mode.value, value: input.value })); }
    catch (e) { /* 忽略 */ }
  };
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || 'null');
    if (stored) {
      mode.value = stored.mode === 'fixed' ? 'fixed' : 'random';
      input.value = stored.value ?? '';
    }
  } catch (e) { /* 忽略 */ }
  update();
  mode.addEventListener('change', () => { update(); save(); });
  input.addEventListener('input', save);
}
bindSeedControl('i2v', 'studio.draft.videoSeed');
bindSeedControl('adv', 'studio.draft.imageSeed');
$('#i2v-model').dispatchEvent(new Event('change'));
function renderMaterialSlot(prefix, current, actionsId = prefix + '-actions') {
  const preview = $('#' + prefix + '-prev');
  const hasImage = Boolean(current);
  const url = current?.fullUrl || current?.url;
  if (!hasImage) preview.replaceChildren();
  else if (preview.querySelector('img')?.getAttribute('src') !== url) {
    preview.innerHTML = '<div class="prev-wrap"><img class="nsfw-media" src="' + esc(url) +
      '" alt="' + esc(current.label || '素材预览') + '" title="点击查看"></div>';
    if (current.type === 'ref' || current.libraryRef || ['edit-outfit', 'smart-outfit'].includes(prefix)) {
      enableMaterialZoomKey(preview.querySelector('img'), current.label || '素材预览');
    }
  }
  preview.hidden = !hasImage;
  $('#' + prefix + '-drop').hidden = hasImage;
  $('#' + prefix + '-preview-actions').hidden = !hasImage;
  $$('#' + actionsId + ' button[data-save-kind]').forEach(button => {
    if (button.dataset.saveLib === 'costume') {
      button.disabled = costumeSaveDisabled(current);
      return;
    }
    const crossLibrary = state.mode === 'compose' && ['identity', 'pose'].includes(button.dataset.saveKind)
      && current?.type === 'ref' && current.library !== button.dataset.saveLib;
    button.disabled = (!current?.file && !crossLibrary) || current?.libraryRef?.library === button.dataset.saveLib;
  });
  const undo = $('#' + actionsId + ' [data-undo-material]');
  if (undo) undo.hidden = !previousMaterials[undo.dataset.undoMaterial];
}
$$('[data-undo-material]').forEach(button => {
  button.addEventListener('click', () => {
    const kind = button.dataset.undoMaterial;
    const previous = previousMaterials[kind];
    if (!previous) return;
    previousMaterials[kind] = null;
    saveMaterialSelection(kind, previous);
    renderPicks();
    button.parentElement.querySelector('[aria-haspopup="dialog"]')?.focus({ preventScroll: true });
    toast('已恢复上一张素材');
  });
});
function renderPreviews() {
  renderMaterialSlot('edit', state.source, 'edit-source-actions');
  renderMaterialSlot('edit-outfit', state.editOutfit1, 'edit-costume-actions');
  updateHint();
  renderMaterialSlot('fs-target', state.target);
  updateTargetMaskButton();
  renderMaterialSlot('i2v', state.i2vImage);
  renderMaterialSlot('i2v-end', state.i2vEndImage);
  renderMaterialSlot('smart-outfit', state.smartOutfitImage);
  updateCostumeSave();
  renderMaterialSlot('compose-image3', state.composeImage3);
  $$('[data-clear-upload]').forEach(b => {
    b.onclick = (e) => {
      e.stopPropagation();
      const kind = b.dataset.clearUpload;
      if (Object.hasOwn(previousMaterials, kind)) previousMaterials[kind] = null;
      saveMaterialSelection(kind, null);
      if (['fsIdentity', 'identity', 'pose'].includes(kind)) renderPicks();
      renderPreviews();
      updateHint();
      const drop = {
        source: '#edit-drop', fsIdentity: '#fs-identity-drop', target: '#fs-target-drop',
        identity: '#compose-identity-drop', pose: '#compose-pose-drop', composeImage3: '#compose-image3-drop',
        editOutfit1: '#edit-outfit-drop', editOutfit2: '#edit-outfit-drop',
        smartOutfitImage: '#smart-outfit-drop', i2vImage: '#i2v-drop', i2vEndImage: '#i2v-end-drop',
      }[kind];
      if (drop) $(drop).focus();
    };
  });
  $$('[data-save-lib]').forEach(b => {
    b.onclick = async (e) => {
      e.stopPropagation();
      const cur = state[b.dataset.saveKind];
      if (!cur || b.disabled) return;
      if (b.dataset.saveLib === 'costume') {
        if (costumeSaveBusy || savedCostumeFiles.has(cur) || (cur.file && savedCostumeFiles.has(cur.file))) return;
        costumeSaveBusy = true;
        updateCostumeSave();
        try {
          const file = cur.file || await fetchMaterialFile(cur.fullUrl, cur.name || 'costume.webp');
          await uploadCostumeToLibrary(file);
          savedCostumeFiles.add(file);
          savedCostumeFiles.add(cur);
          toast('已加入个人服装库');
        } catch (error) {
          toast('保存服装失败：' + error.message);
        } finally {
          costumeSaveBusy = false;
          renderPicks();
          renderPreviews();
          updateCostumeSave();
        }
        return;
      }
      if (cur.file) { await uploadLibrary(b.dataset.saveLib, cur.file); return; }
      b.disabled = true;
      try {
        const file = await fetchMaterialFile(cur.fullUrl, cur.name);
        await uploadLibrary(b.dataset.saveLib, file);
      } catch (error) {
        toast(error.message);
      } finally {
        renderPicks();
      }
    };
  });
}

/* ---------- 换脸区域遮罩 ---------- */
const faceMaskDialog = $('#face-mask-dialog');
const faceMaskStage = $('#face-mask-stage');
const faceMaskImage = $('#face-mask-img');
const faceMaskBox = $('#face-mask-box');
const faceMaskEffect = $('#face-mask-effect');
const faceMaskPreviewToggle = $('#face-mask-preview-toggle');
const faceMaskHelp = $('#face-mask-help');
const faceMaskEditHelp = faceMaskHelp.textContent;
let faceMaskPreview = false;
let faceMaskTarget = null;
let faceMaskDraft = null;
let faceMaskDrag = null;

function updateTargetMaskButton() {
  const masked = Boolean(state.target?.mask);
  const button = $('#fs-target-mask');
  button.setAttribute('aria-pressed', String(masked));
  button.textContent = masked ? '已遮罩' : '遮罩';
}

function renderFaceMask() {
  faceMaskBox.hidden = !faceMaskDraft || faceMaskPreview;
  faceMaskPreviewToggle.disabled = !faceMaskDraft || !faceMaskImage.naturalWidth;
  $('#face-mask-off').disabled = !faceMaskDraft && !faceMaskTarget?.mask;
  if (!faceMaskDraft) return;
  const { left, top, right, bottom } = faceMaskDraft;
  faceMaskBox.style.left = left * 100 + '%';
  faceMaskBox.style.top = top * 100 + '%';
  faceMaskBox.style.width = (right - left) * 100 + '%';
  faceMaskBox.style.height = (bottom - top) * 100 + '%';
}

function setFaceMaskPreview(preview) {
  faceMaskPreview = preview;
  faceMaskStage.classList.toggle('is-preview', preview);
  faceMaskEffect.hidden = !preview;
  faceMaskPreviewToggle.setAttribute('aria-pressed', String(preview));
  faceMaskPreviewToggle.textContent = preview ? '继续调整' : '效果预览';
  faceMaskHelp.textContent = preview ? '这是生成时使用的目标参考图。点击「继续调整」可修改选区。' : faceMaskEditHelp;
  if (!preview) faceMaskEffect.width = 0;
  renderFaceMask();
}

faceMaskImage.addEventListener('load', renderFaceMask);
faceMaskPreviewToggle.addEventListener('click', () => {
  if (faceMaskPreview) {
    setFaceMaskPreview(false);
    return;
  }
  if (!faceMaskDraft || !faceMaskImage.naturalWidth) return;
  try {
    drawFaceswapMask(faceMaskEffect, faceMaskImage, faceMaskDraft);
    setFaceMaskPreview(true);
  } catch (error) {
    faceMaskHelp.textContent = '预览失败：' + error.message;
  }
});

$('#fs-target-mask').addEventListener('click', () => {
  if (!state.target) return;
  faceMaskTarget = state.target;
  faceMaskDraft = faceMaskTarget.mask || null;
  faceMaskDrag = null;
  const revealed = Boolean($('#fs-target-prev img.revealed'));
  faceMaskImage.classList.toggle('revealed', revealed);
  faceMaskEffect.classList.toggle('revealed', revealed);
  $('#face-mask-reveal').hidden = !nsfwOn || revealed;
  faceMaskImage.src = faceMaskTarget.url;
  setFaceMaskPreview(false);
  faceMaskDialog.showModal();
});

$('#face-mask-reveal').addEventListener('click', () => {
  faceMaskImage.classList.add('revealed');
  faceMaskEffect.classList.add('revealed');
  $('#face-mask-reveal').hidden = true;
  $('#face-mask-cancel').focus({ preventScroll: true });
});
function commitFaceMask(mask) {
  if (faceMaskTarget && state.target === faceMaskTarget) {
    faceMaskTarget.mask = mask;
    idbPut('target', faceMaskTarget.file, mask);
    updateTargetMaskButton();
    toast(mask ? '已保存遮罩' : '已关闭遮罩');
  }
  faceMaskDialog.close();
}

$('#face-mask-off').addEventListener('click', () => commitFaceMask(null));
$('#face-mask-cancel').addEventListener('click', () => faceMaskDialog.close());
$('#face-mask-save').addEventListener('click', () => commitFaceMask(faceMaskDraft));
faceMaskDialog.addEventListener('close', () => {
  if (faceMaskDialog.open) return;
  faceMaskTarget = null;
  faceMaskDraft = null;
  faceMaskDrag = null;
  faceMaskImage.removeAttribute('src');
  setFaceMaskPreview(false);
});

function maskClamp(value, min = 0, max = 1) { return Math.max(min, Math.min(max, value)); }
function maskPoint(event) {
  const rect = faceMaskStage.getBoundingClientRect();
  return {
    x: maskClamp((event.clientX - rect.left) / rect.width),
    y: maskClamp((event.clientY - rect.top) / rect.height),
  };
}
function faceMaskGesture(drag, point) {
  const { start, box, edge } = drag;
  const dx = point.x - start.x;
  const dy = point.y - start.y;
  if (edge) {
    const next = { ...box };
    if (edge.includes('w')) next.left = maskClamp(box.left + dx, 0, box.right - .015);
    else next.right = maskClamp(box.right + dx, box.left + .015, 1);
    if (edge.includes('n')) next.top = maskClamp(box.top + dy, 0, box.bottom - .015);
    else next.bottom = maskClamp(box.bottom + dy, box.top + .015, 1);
    return next;
  }
  if (box) {
    const x = maskClamp(dx, -box.left, 1 - box.right);
    const y = maskClamp(dy, -box.top, 1 - box.bottom);
    return { left: box.left + x, top: box.top + y, right: box.right + x, bottom: box.bottom + y };
  }
  if (Math.abs(dx) < .015 || Math.abs(dy) < .015) return drag.previous;
  return {
    left: Math.min(start.x, point.x), top: Math.min(start.y, point.y),
    right: Math.max(start.x, point.x), bottom: Math.max(start.y, point.y),
  };
}
faceMaskStage.addEventListener('pointerdown', event => {
  if (event.button !== 0 || faceMaskPreview || faceMaskDrag || !faceMaskImage.naturalWidth) return;
  event.preventDefault();
  faceMaskDrag = {
    id: event.pointerId, start: maskPoint(event), previous: faceMaskDraft,
    box: faceMaskBox.contains(event.target) ? faceMaskDraft : null, edge: event.target.dataset.edge,
  };
  faceMaskStage.setPointerCapture(event.pointerId);
});
function updateFaceMaskDrag(event) {
  if (faceMaskDrag?.id !== event.pointerId) return;
  faceMaskDraft = faceMaskGesture(faceMaskDrag, maskPoint(event));
  renderFaceMask();
}
faceMaskStage.addEventListener('pointermove', updateFaceMaskDrag);
faceMaskStage.addEventListener('pointerup', event => {
  updateFaceMaskDrag(event);
  if (faceMaskDrag?.id === event.pointerId) faceMaskDrag = null;
});
faceMaskStage.addEventListener('lostpointercapture', event => {
  if (faceMaskDrag?.id !== event.pointerId) return;
  faceMaskDraft = faceMaskDrag.previous;
  faceMaskDrag = null;
  renderFaceMask();
});

function drawFaceswapMask(canvas, image, mask) {
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('无法处理换脸区域遮罩');
  ctx.drawImage(image, 0, 0);
  const { left, top, right, bottom } = mask;
  const x = Math.floor(left * canvas.width);
  const y = Math.floor(top * canvas.height);
  const width = Math.ceil(right * canvas.width) - x;
  const height = Math.ceil(bottom * canvas.height) - y;
  const shorterSide = Math.min(width, height);
  const blockSize = Math.max(4, shorterSide / 4);
  const sample = document.createElement('canvas');
  sample.width = Math.max(1, Math.round(width / blockSize));
  sample.height = Math.max(1, Math.round(height / blockSize));
  const sampleContext = sample.getContext('2d');
  sampleContext.imageSmoothingQuality = 'high';
  sampleContext.drawImage(image, x, y, width, height, 0, 0, sample.width, sample.height);

  const mosaic = document.createElement('canvas');
  mosaic.width = width;
  mosaic.height = height;
  const mosaicContext = mosaic.getContext('2d');
  mosaicContext.imageSmoothingEnabled = false;
  mosaicContext.drawImage(sample, 0, 0, width, height);

  const feather = Math.min(12, shorterSide * .04);
  mosaicContext.globalCompositeOperation = 'destination-in';
  for (const [dx, dy] of [[width, 0], [0, height]]) {
    const fade = feather / (dx || dy);
    const gradient = mosaicContext.createLinearGradient(0, 0, dx, dy);
    gradient.addColorStop(0, '#0000');
    gradient.addColorStop(fade, '#000');
    gradient.addColorStop(1 - fade, '#000');
    gradient.addColorStop(1, '#0000');
    mosaicContext.fillStyle = gradient;
    mosaicContext.fillRect(0, 0, width, height);
  }
  ctx.globalAlpha = .95;
  ctx.drawImage(mosaic, x, y);
  ctx.globalAlpha = 1;
}

async function faceswapTargetFile(target) {
  if (!target.mask) return target.file;
  const image = new Image();
  image.src = target.url;
  await image.decode();
  const canvas = document.createElement('canvas');
  drawFaceswapMask(canvas, image, target.mask);
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
  if (!blob) throw new Error('无法保存遮罩后的图片');
  return new File([blob], 'target-masked.png', { type: 'image/png' });
}

/* 剪贴板粘贴图片 */
function pasteFileName(file) {
  const ext = file.type === 'image/jpeg' ? 'jpg' : file.type === 'image/webp' ? 'webp' : 'png';
  return `pasted_${Date.now()}.${ext}`;
}
function pasteTargetKind() {
  if (state.mode === 'i2v') {
    if (lastUploadKind === 'i2vImage' || lastUploadKind === 'i2vEndImage') return lastUploadKind;
    if (document.activeElement?.closest('#i2v-end-material')) return 'i2vEndImage';
    return 'i2vImage';
  }
  if (state.mode === 'edit') return lastUploadKind === 'editOutfit1' ? lastUploadKind : 'source';
  if (state.mode === 'faceswap') {
    if (lastUploadKind === 'fsIdentity' || lastUploadKind === 'target') return lastUploadKind;
    if (document.activeElement?.closest('#fs-identity-material')) return 'fsIdentity';
    if (document.activeElement?.closest('#fs-target-material')) return 'target';
    return state.fsIdentity ? 'target' : 'fsIdentity';
  }
  if (state.mode === 'smart_pose' && lastUploadKind === 'smartOutfitImage') return lastUploadKind;
  if (state.mode === 'compose' && lastUploadKind === 'composeImage3') return lastUploadKind;
  if (lastUploadKind === 'identity' || lastUploadKind === 'pose') return lastUploadKind;
  if (document.activeElement?.closest('#compose-identity-material')) return 'identity';
  if (document.activeElement?.closest('#compose-pose-material')) return 'pose';
  return state.identity ? 'pose' : 'identity';
}
async function handlePastedImage(raw) {
  let file = raw;
  try {
    file = new File([raw], pasteFileName(raw), { type: raw.type || 'image/png' });
  } catch (e) { /* 部分浏览器不允许构造 File，直接用原始 blob */ }
  if (state.view === 'avatars') { await uploadLibrary('avatar', file); return; }
  if (state.view === 'poses') { await uploadLibrary('pose', file); return; }
  if (state.view !== 'workbench') { toast('请在工作台或素材库页面粘贴图片'); return; }
  const kind = pasteTargetKind();
  lastUploadKind = null;
  setUpload(kind, file);
  renderPicks();
  renderPreviews();
  const names = { source: '人物照片', target: '目标照片', identity: '人物照片', pose: '姿势参考图', fsIdentity: '人物照片', i2vImage: '首帧图', i2vEndImage: '尾帧图' };
  toast(`已粘贴为${names[kind] || '图片'}`);
}
document.addEventListener('paste', e => {
  if ($('#prompt-drawer').open || faceMaskDialog.open || $('#material-library-drawer').open ||
      smartCostumeDrawer.open || smartCostumeDialog.open) return;
  const items = e.clipboardData ? [...e.clipboardData.items] : [];
  const it = items.find(x => x.kind === 'file' && x.type && x.type.startsWith('image/'));
  if (!it) return;
  const raw = it.getAsFile();
  if (!raw) return;
  e.preventDefault();
  handlePastedImage(raw);
});

/* ---------- 头像库 / 姿势库 ---------- */
const materialLibraryDrawer = $('#material-library-drawer');
const materialZoom = $('#material-zoom');
const materialZoomImage = $('#material-zoom-img');
let materialZoomTrigger = null;
let materialPoseDetail = null;

function openMaterialZoom(src, label, trigger, detail = null) {
  if (materialPicker?.busy || materialZoom.open) return;
  materialZoomTrigger = trigger;
  materialPoseDetail = detail;
  setMaterialEditor();
  materialZoom.toggleAttribute('data-pose', Boolean(detail));
  $('#material-pose-detail').hidden = $('#material-pose-actions').hidden = !detail;
  if (detail) {
    const avatar = Boolean(detail.avatar);
    const canManage = (detail.avatar || detail.pose).can_edit === true || currentUser?.role === 'admin';
    $('#material-pose-edit').hidden = $('#material-pose-delete').hidden = !canManage;
    $('#material-pose-pick').hidden = !detail.pick;
    $('#material-pose-actions').hidden = !canManage && !detail.pick;
    $('#material-pose-delete').textContent = avatar ? '删除头像' : '删除当前视角';
    if (avatar) renderMaterialAvatarDetail(detail.avatar);
    else renderMaterialPoseDetail(detail.pose);
  }
  $('#material-zoom-title').textContent = label;
  $('#material-zoom-library').textContent = detail?.avatar ? '头像库' : detail?.pose ? '姿势库' : '';
  $('#material-zoom-mark use').setAttribute('href', detail?.avatar ? '#studio-avatar' : detail?.pose ? '#studio-pose' : '#studio-image');
  $('#material-zoom-error').hidden = true;
  materialZoomImage.alt = label;
  materialZoomImage.hidden = false;
  materialZoomImage.src = src;
  materialZoom.showModal();
  materialZoom.querySelector(".pd-scroll").scrollTop = 0;
}

function openReferenceDetail(ref, trigger, pick = null, source = null) {
  const isPose = ref.library === 'pose';
  const catalog = isPose ? state.poses : state.portraits;
  const item = catalog.find(entry => entry.name === ref.name) || ref;
  const label = isPose ? poseDisplayName(item) : item.label;
  const route = isPose ? 'ref_pose_img' : 'ref_portrait_img';
  const detail = isPose ? { pose: item, pick } : { avatar: item, pick };
  openMaterialZoom(source || 'api/' + route + '/' + encodeURIComponent(item.name), label, trigger, detail);
}

function renderMaterialAvatarDetail(avatar) {
  $('#material-pose-clothing').hidden = true;
  const meta = $('#material-pose-meta');
  meta.textContent = avatar.category && avatar.category !== '未分类' ? avatar.category : '';
  meta.hidden = !meta.textContent;
  $('#material-detail-first-label').textContent = '发长';
  $('#material-detail-second-label').textContent = '发型';
  $('#material-pose-prompt').textContent = avatar.hair || '未标注';
  $('#material-pose-scene').textContent = avatar.hairstyle || '未标注';
}

function renderMaterialPoseDetail(pose) {
  $('#material-pose-clothing').hidden = false;
  const metadata = [pose.category === '未分类' ? '' : pose.category,
    pose.view === '未标注' ? '' : pose.view, posePeopleLabels[pose.people]];
  const meta = $('#material-pose-meta');
  meta.textContent = metadata.filter(Boolean).join(' · ');
  meta.hidden = !meta.textContent;
  $('#material-detail-first-label').textContent = '姿势提示词';
  $('#material-detail-second-label').textContent = '场景提示词';
  $('#material-pose-prompt').textContent = pose.pose_prompt || '未填写';
  $('#material-pose-scene').textContent = pose.scene_prompt || '未填写';
  $('#material-pose-outfit').textContent = pose.outfit_prompt || '未填写';
}

$('#material-pose-edit').addEventListener('click', () => {
  if (materialPoseDetail?.avatar) openAvatarMeta(materialPoseDetail.avatar);
  else if (materialPoseDetail?.pose) openPosePeople(materialPoseDetail.pose);
});
$('#material-pose-pick').addEventListener('click', () => {
  const detail = materialPoseDetail;
  if (!detail?.pick) return;
  materialZoom.close();
  detail.pick();
});
$('#material-pose-delete').addEventListener('click', async event => {
  const detail = materialPoseDetail;
  if (!detail) return;
  const title = $('#material-zoom-title').textContent;
  if (!confirm(detail.avatar ? `从头像库删除「${title}」？` : `从姿势库删除「${title}」的当前视角？`)) return;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    if (detail.avatar) await deleteAvatarReference(detail.avatar);
    else await deletePoseView(detail.pose);
    if (materialPoseDetail === detail) materialZoom.close();
    toast('已删除');
  } catch (error) {
    toast('删除失败：' + error.message);
  } finally {
    button.disabled = false;
  }
});

function enableMaterialZoomKey(image, label) {
  image.dataset.materialZoom = '';
  image.tabIndex = 0;
  image.setAttribute('role', 'button');
  image.setAttribute('aria-label', '放大预览：' + label);
  image.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      image.click();
    }
  });
}

function setMaterialEditor(kind = '') {
  for (const [type, form, footer] of [
    ['avatar', '#avatar-meta-form', '#avatar-meta-actions'],
    ['pose', '#pose-people-form', '#pose-people-actions'],
  ]) {
    $(form).hidden = $(footer).hidden = kind !== type;
  }
  $('#material-zoom-picture').hidden = Boolean(kind);
  $('#material-pose-detail').hidden = Boolean(kind) || !materialPoseDetail;
  $('#material-pose-actions').hidden = Boolean(kind) || !materialPoseDetail ||
    ['#material-pose-edit', '#material-pose-pick'].every(selector => $(selector).hidden);
  materialZoom.dataset.editor = kind;
  $('#material-zoom-close').setAttribute('aria-label', kind ? '取消编辑' : '关闭大图');
  if (kind) materialZoom.querySelector('.pd-scroll').scrollTop = 0;
}
function closeMaterialZoom() {
  if ($('#material-zoom-close').disabled) return;
  if (materialZoom.dataset.editor === 'avatar') closeAvatarMeta();
  else if (materialZoom.dataset.editor === 'pose') closePosePeople();
  else materialZoom.close();
}
$('#material-zoom-close').addEventListener('click', closeMaterialZoom);
materialZoomImage.addEventListener('error', () => {
  if (!materialZoom.open) return;
  materialZoomImage.hidden = true;
  $('#material-zoom-error').hidden = false;
});
materialZoom.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  event.preventDefault();
  event.stopPropagation();
  closeMaterialZoom();
});
materialZoom.addEventListener('cancel', event => {
  event.preventDefault();
  closeMaterialZoom();
});
materialZoom.addEventListener('close', () => {
  if (materialZoom.open) return;
  materialZoomImage.removeAttribute('src');
  materialZoomTrigger?.focus({ preventScroll: true });
  materialZoomTrigger = null;
  materialPoseDetail = null;
});
function materialZoomGallery(kind, trigger) {
  if (kind === 'avatar') {
    const tiles = $$('#avatar-grid .tile').filter(tile => tile.dataset.refName);
    const current = trigger?.closest?.('.tile') || null;
    return {
      list: tiles.map(tile => ({
        url: 'api/ref_portrait_img/' + encodeURIComponent(tile.dataset.refName),
        thumb: tile.querySelector('img')?.src || '',
        cap: tile.dataset.refLabel || '',
      })),
      index: Math.max(0, tiles.indexOf(current)),
    };
  }
  if (kind === 'pose') {
    const images = $$('#pose-grid .posecard .mainimg').filter(image => image.dataset.refName);
    const current = trigger?.matches?.('.mainimg') ? trigger
      : trigger?.closest?.('.posecard')?.querySelector('.mainimg');
    return {
      list: images.map(image => ({
        url: 'api/ref_pose_img/' + encodeURIComponent(image.dataset.refName),
        thumb: image.src,
        cap: image.dataset.zoomLabel || '',
      })),
      index: Math.max(0, images.indexOf(current)),
    };
  }
  return null;
}
materialZoomImage.addEventListener('click', () => {
  const src = materialZoomImage.currentSrc || materialZoomImage.src;
  if (!src) return;
  const label = $('#material-zoom-title').textContent;
  const gallery = materialPoseDetail?.avatar ? materialZoomGallery('avatar', materialZoomTrigger)
    : materialPoseDetail?.pose ? materialZoomGallery('pose', materialZoomTrigger) : null;
  materialZoom.close();
  openLightbox(src, label || '大图', null, false,
    gallery && gallery.list.length > 1 ? gallery : undefined);
});
materialZoom.addEventListener('click', event => {
  if (event.target !== materialZoom || materialZoom.dataset.editor) return;
  const bounds = materialZoom.getBoundingClientRect();
  if (event.clientX < bounds.left || event.clientX > bounds.right ||
      event.clientY < bounds.top || event.clientY > bounds.bottom) closeMaterialZoom();
});
const materialLibraryBody = $('#material-library-body');
const materialLibraryStatus = $('#material-library-status');
let materialPicker = null;

function setMaterialLibraryStatus(text, warning = false) {
  materialLibraryStatus.textContent = text;
  materialLibraryStatus.hidden = !text;
  materialLibraryStatus.classList.toggle('warn', warning);
}

function openMaterialLibrary(view, kind) {
  if (materialPicker) return;
  const section = $('#view-' + view);
  const marker = document.createComment('material library position');
  section.before(marker);
  materialPicker = { view, kind, mode: state.mode, section, marker, busy: false };
  $('#material-library-title').textContent = view === 'avatars' ? '头像库' : '姿势库';
  $('#material-library-icon use').setAttribute('href', view === 'avatars' ? '#studio-avatar' : '#studio-pose');
  $('#material-library-target').textContent = kind === 'source' ? '人物照片'
    : state.mode === 'compose' ? ({ identity: '图1', pose: '图2', composeImage3: '图3' }[kind])
    : kind === 'pose' ? '姿势参考图' : '人物照片';
  setMaterialLibraryStatus('');
  materialLibraryBody.appendChild(section);
  section.hidden = false;
  materialLibraryBody.scrollTop = 0;
  materialLibraryDrawer.showModal();
  $('#material-library-title').focus({ preventScroll: true });
  if (view === 'avatars') loadPortraits();
  else applyPoseSource();
}

function closeMaterialLibrary() {
  if (!materialPicker || materialPicker.busy) return;
  const { section, marker, view } = materialPicker;
  materialPicker = null;
  section.hidden = state.view !== view;
  marker.replaceWith(section);
  materialLibraryDrawer.close();
}

$('#material-library-close').addEventListener('click', closeMaterialLibrary);
materialLibraryDrawer.addEventListener('cancel', event => {
  event.preventDefault();
  closeMaterialLibrary();
});
materialLibraryDrawer.addEventListener('click', event => {
  if (event.target !== materialLibraryDrawer) return;
  const rect = materialLibraryDrawer.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeMaterialLibrary();
});

async function selectMaterial(item, view, importRef = null) {
  const picker = materialPicker;
  if (!picker || picker.view !== view || picker.busy) return;
  picker.busy = true;
  const close = $('#material-library-close');
  close.disabled = true;
  setMaterialLibraryStatus('正在导入…');
  let success = false;
  try {
    const ref = importRef ? await importRef(item) : item;
    if (picker.kind === 'source' || picker.kind === 'composeImage3') {
      const endpoint = view === 'avatars' ? 'ref_portrait_img' : 'ref_pose_img';
      const file = await fetchMaterialFile('api/' + endpoint + '/' + encodeURIComponent(ref.name), (ref.label || 'library') + '.webp');
      setUpload(picker.kind, file, draftRef(picker.kind, { ...ref, library: view === 'poses' ? 'pose' : 'avatar' }));
    } else if (picker.mode === 'faceswap') {
      setFsIdentityRef(ref);
    } else {
      const library = view === 'poses' ? 'pose' : 'avatar';
      const label = ref.label + (ref.view ? ' · ' + ref.view : '');
      replaceMaterialSelection(picker.kind, draftRef(picker.kind, { ...ref, label, library }));
    }
    renderPicks();
    renderPreviews();
    success = true;
  } catch (error) {
    setMaterialLibraryStatus(error.message, true);
  } finally {
    picker.busy = false;
    close.disabled = false;
  }
  if (success) {
    closeMaterialLibrary();
    toast('已从素材库导入');
  }
}

async function loadPortraits() {
  if (!state.portraits.length) {
    try {
      const r = await api('api/ref_portraits');
      state.portraits = r.portraits || [];
      state.avatarMeta = { categories: r.categories || [], hairs: r.hairs || [], hairstyles: r.hairstyles || [] };
    } catch (e) { state.portraits = []; }
    state.portraitsFailed = state.portraits.length === 0;
    state.faceswapSuggest = [];
    state.identitySuggest = [];
    renderAvatarTabs();
  }
  renderPortraits($('#avatar-search').value || '');
}

function avatarScopedPortraits() {
  return state.portraits.filter(p => libraryItemVisible('avatar', p.name, p.library_scope, p.is_mine));
}

function renderAvatarHairstyleOptions() {
  const sel = $('#avatar-hairstyle');
  if (!sel) return;
  const styles = [...new Set(avatarScopedPortraits().map(p => p.hairstyle).filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, 'zh'));
  const current = sel.value;
  sel.replaceChildren(new Option('全部发型', ''), ...styles.map(style => new Option(style, style)));
  sel.value = styles.includes(current) ? current : '';
}

function renderAvatarTabs() {
  const box = $('#avatar-tabs');
  const scoped = avatarScopedPortraits();
  const categories = new Set(scoped.map(p => p.category).filter(Boolean));
  if (state.avatarTab.startsWith('cat:') && !categories.has(state.avatarTab.slice(4))) state.avatarTab = 'all';
  const hairs = state.avatarMeta.hairs || [];
  if (state.avatarHair && !scoped.some(p => p.hair === state.avatarHair)) state.avatarHair = '';
  box.innerHTML = '';
  const add = (label, value) => {
    const b = document.createElement('button');
    b.textContent = label;
    b.type = 'button';
    b.setAttribute('aria-pressed', String(state.avatarTab === value));
    b.onclick = () => {
      state.avatarTab = value;
      state.avatarPage = 1;
      for (const button of box.children) button.setAttribute('aria-pressed', String(button === b));
      renderPortraits($('#avatar-search').value || '');
    };
    box.appendChild(b);
  };
  add(`全部 (${scoped.length})`, 'all');
  (state.avatarMeta.categories || []).forEach(c => {
    const n = scoped.filter(p => p.category === c).length;
    if (n) add(`${c} (${n})`, 'cat:' + c);
  });
  renderAvatarHairstyleOptions();
  const hairBox = $('#avatar-hair-length');
  if (hairBox) {
    const buttons = [['全部长度', '']];
    for (const hair of hairs) {
      const count = scoped.filter(p => p.hair === hair).length;
      if (count) buttons.push([`${hair} (${count})`, hair]);
    }
    hairBox.replaceChildren(...buttons.map(([label, value]) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.dataset.hair = value;
      button.setAttribute('aria-pressed', String(state.avatarHair === value));
      button.onclick = () => {
        state.avatarHair = value;
        state.avatarPage = 1;
        for (const item of hairBox.children) item.setAttribute('aria-pressed', String(item === button));
        renderPortraits($('#avatar-search').value || '');
      };
      return button;
    }));
  }
}
function avatarPageSize() {
  const box = $('#avatar-grid');
  const w = box ? box.clientWidth : 0;
  if (!w) return 48;
  const gap = 12, min = 112;
  let cols = 0;
  try { cols = getComputedStyle(box).gridTemplateColumns.split(' ').filter(Boolean).length; } catch (e) { cols = 0; }
  if (!cols) cols = Math.max(1, Math.floor((w + gap) / (min + gap)));
  return cols * 5;
}

function renderPortraits(filter) {
  const box = $('#avatar-grid');
  const f = filter.trim().toLowerCase();
  const style = $('#avatar-hairstyle').value;
  const tab = state.avatarTab;
  const list = state.portraits.filter(p => {
    if (!libraryItemVisible('avatar', p.name, p.library_scope, p.is_mine)) return false;
    if (tab.startsWith('cat:') && p.category !== tab.slice(4)) return false;
    if (state.avatarHair && p.hair !== state.avatarHair) return false;
    if (style && p.hairstyle !== style) return false;
    if (f) {
      const hay = `${p.label} ${p.hairstyle} ${p.id} ${p.category} ${p.hair}`.toLowerCase();
      if (!hay.includes(f)) return false;
    }
    return true;
  });
  const total = list.length;
  const PAGE = avatarPageSize();
  $('#avatar-total').textContent = `${total.toLocaleString()} 个素材`;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  if (state.avatarPage > pages) state.avatarPage = pages;
  const pageList = list.slice((state.avatarPage - 1) * PAGE, state.avatarPage * PAGE);
  if (!list.length) { box.innerHTML = '<div class="empty">暂无头像</div>'; renderPager($('#avatar-pager'), 0, 1, PAGE, () => {}); return; }
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  pageList.forEach(p => {
    const d = document.createElement('div');
    const activeId = materialPicker?.mode === 'faceswap' ? state.fsIdentity : state.identity;
    d.className = 'tile' + (activeId && activeId.name === p.name ? ' on' : '');
    d.dataset.refName = p.name;
    d.dataset.refLabel = p.label;
    d.innerHTML = `<img class="nsfw-media" loading="lazy" src="api/ref_portrait_thumb/${encodeURIComponent(p.name)}" alt="">` +
      `<div class="cap"><b>${esc(p.label)}</b><span>${esc(p.category)} · ${esc(p.hair)}${p.hot ? ' · Top10' : ''}</span></div>` +
      `<button class="use">+ 加入配方</button>`;
    const pick = () => {
      if (materialPicker?.view === 'avatars') { selectMaterial(p, 'avatars'); return; }
      openMaterialRecipe();
      setIdentityRef(p);
      renderPicks();
      toast('头像已加入自由组合 · 图1');
    };
    const image = d.querySelector('img');
    enableMaterialZoomKey(image, p.label);
    d.onclick = () => openReferenceDetail({ ...p, library: 'avatar' }, image, pick);
    const useBtn = d.querySelector('.use');
    if (useBtn) useBtn.onclick = (e) => { e.stopPropagation(); pick(); };
    addLibraryCardActions(d, 'avatar', p.name, {
      scope: p.library_scope,
      apply: pick, detail: () => d.click(),
      edit: p.can_edit ? () => { d.click(); $('#material-pose-edit').click(); } : null,
      remove: p.can_edit ? () => { d.click(); $('#material-pose-delete').click(); } : null,
    });
    frag.appendChild(d);
  });
  box.appendChild(frag);
  renderPager($('#avatar-pager'), total, state.avatarPage, PAGE, p => {
    state.avatarPage = p;
    renderPortraits(filter);
  });
}
function renderPager(box, total, page, pageSize, go) {
  if (!box) return;
  box.innerHTML = '';
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (pages <= 1) return;
  const prev = document.createElement('button');
  prev.textContent = '上一页';
  prev.disabled = page <= 1;
  prev.onclick = () => go(page - 1);
  const info = document.createElement('span');
  info.className = 'hint';
  info.textContent = `${page} / ${pages}`;
  const next = document.createElement('button');
  next.textContent = '下一页';
  next.disabled = page >= pages;
  next.onclick = () => go(page + 1);
  box.append(prev, info, next);
}
$('#avatar-search').addEventListener('input', e => { state.avatarPage = 1; renderPortraits(e.target.value); });
$('#avatar-hairstyle').addEventListener('change', () => { state.avatarPage = 1; renderPortraits($('#avatar-search').value || ''); });
let avatarResizeTimer = null;
window.addEventListener('resize', () => {
  if (state.view !== 'avatars' && materialPicker?.view !== 'avatars') return;
  clearTimeout(avatarResizeTimer);
  avatarResizeTimer = setTimeout(() => renderPortraits($('#avatar-search').value || ''), 250);
});

let avatarMetaEditing = null;
function _fillDatalist(sel, values) {
  const dl = $(sel);
  if (!dl) return;
  dl.innerHTML = '';
  [...new Set(values)].filter(Boolean).forEach(v => {
    const o = document.createElement('option');
    o.value = v;
    dl.appendChild(o);
  });
}
function openAvatarMeta(p) {
  avatarMetaEditing = p;
  $('#am-label').value = p.label || '';
  $('#am-category').value = (p.category && p.category !== '未分类') ? p.category : '个人补充';
  $('#am-hair').value = (p.hair && p.hair !== '未标注') ? p.hair : '';
  $('#am-hairstyle').value = p.hairstyle || '';
  const meta = state.avatarMeta || {};
  _fillDatalist('#am-cats', (meta.categories || []).concat(['个人补充']));
  _fillDatalist('#am-hairs', (meta.hairs || []).concat(['短发', '中发', '中长发', '长发', '未标注']));
  $('#am-status').hidden = true;
  setMaterialEditor('avatar');
  $('#am-label').focus();
}
function closeAvatarMeta() {
  avatarMetaEditing = null;
  setMaterialEditor();
  $('#material-pose-edit').focus({ preventScroll: true });
}
async function saveAvatarMeta() {
  const p = avatarMetaEditing;
  if (!p || $('#am-save').disabled) return;
  const payload = {
    name: p.name,
    label: $('#am-label').value.trim(),
    category: $('#am-category').value.trim(),
    hair: $('#am-hair').value.trim(),
    hairstyle: $('#am-hairstyle').value.trim(),
  };
  const btn = $('#am-save');
  const status = $('#am-status');
  status.hidden = true;
  $('#avatar-meta-form fieldset').disabled = $('#am-cancel').disabled = $('#material-zoom-close').disabled = btn.disabled = true;
  btn.textContent = '保存中…';
  try {
    await api('api/ref_portrait_meta', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const draftRefs = Object.values(state.referenceDrafts).flatMap(draft => Object.values(draft));
    for (const ref of [p, ...draftRefs, state.fsIdentity, state.source?.libraryRef]) {
      if (ref?.name === p.name && ref.library !== 'pose') Object.assign(ref, payload);
    }
    saveDraftRefs();
    if (state.source?.file && state.source.libraryRef?.name === p.name) {
      await idbPut('source', state.source.file, null, state.source.libraryRef);
    }
    closeAvatarMeta();
    if (materialZoom.open && materialPoseDetail?.avatar === p) {
      $('#material-zoom-title').textContent = p.label;
      renderMaterialAvatarDetail(p);
    }
    state.portraits = [];
    state.avatarMeta = { categories: [], hairs: [], hairstyles: [] };
    await loadPortraits();
    toast('已保存');
  } catch (e) {
    status.textContent = '保存失败：' + e.message;
    status.hidden = false;
  } finally {
    $('#avatar-meta-form fieldset').disabled = $('#am-cancel').disabled = $('#material-zoom-close').disabled = btn.disabled = false;
    btn.textContent = '保存';
  }
}
$('#am-cancel').addEventListener('click', closeAvatarMeta);
$('#avatar-meta-form').addEventListener('submit', event => {
  event.preventDefault();
  saveAvatarMeta();
});

async function loadPoses() {
  if (!state.poses.length) {
    try {
      const r = await api('api/ref_poses');
      state.poses = r.poses || [];
      state.poseCategories = r.categories || [];
    } catch (e) { state.poses = []; }
    state.posesFailed = state.poses.length === 0;
    state.poseSuggest = [];
  }
  renderPoseTabs();
  if (state.poseSource !== 'vnccs') renderPosesScr($('#pose-search').value || '');
  if (state.mode === 'smart_pose') {
    renderPoseAngles();
    updateHint();
  }
}

const posePeopleLabels = { single: '单人', double: '双人' };
let posePeopleTarget = null;
const poseAnnotationChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('studio.poseAnnotations') : null;

function syncPoseAnnotation({ name, family, code, metadata, changedSections }, persistRefs = true) {
  for (const ref of state.poses) {
    if (ref.family === family && ref.code === code) ref.people = metadata.people;
    if (ref.name === name) Object.assign(ref, metadata);
  }
  for (const draft of Object.values(state.referenceDrafts)) {
    for (const ref of Object.values(draft)) {
      if (ref?.library === 'pose' && ref.name === name) Object.assign(ref, metadata);
    }
  }
  const smart = state.referenceDrafts.smart_pose;
  if (smart.identity && smart.pose?.type === 'ref' && smart.pose.name === name && changedSections.length) {
    syncSmartPosePrompt(changedSections);
  }
  if (persistRefs) saveDraftRefs();
  updateHint();
}

poseAnnotationChannel?.addEventListener('message', event => syncPoseAnnotation(event.data, false));

function poseDisplayName(pose) {
  if (pose.label && !/^user[-_]/i.test(pose.label)) return pose.label;
  return (pose.personal ?? /^user[-_]/i.test(pose.name)) ? '个人姿势' : (pose.category || pose.label || '');
}

function poseCategory(pose) {
  const personal = pose.personal ?? (/^user[-_]/i.test(pose.name) || /^user[-_]/i.test(pose.label || ''));
  return personal ? '个人姿势' : pose.category;
}

function openPosePeople(pose) {
  posePeopleTarget = pose;
  $('#pose-people-label').value = pose.label && !/^user[-_]/i.test(pose.label) ? pose.label : '';
  $('#pose-people-value').value = pose.people || '';
  $('#pose-action-prompt').value = pose.pose_prompt || '';
  $('#pose-scene-prompt').value = pose.scene_prompt || '';
  $('#pose-outfit-prompt').value = pose.outfit_prompt || '';
  $('#pose-people-status').hidden = true;
  setMaterialEditor('pose');
  $('#pose-people-value').focus();
}

function closePosePeople() {
  posePeopleTarget = null;
  setMaterialEditor();
  $('#material-pose-edit').focus({ preventScroll: true });
}

$('#pose-people-cancel').addEventListener('click', closePosePeople);
$('#pose-people-form').addEventListener('submit', async event => {
  event.preventDefault();
  const pose = posePeopleTarget;
  const controls = $('#pose-people-form fieldset');
  if (!pose || controls.disabled) return;
  const label = $('#pose-people-label').value.trim();
  const people = $('#pose-people-value').value;
  const prompts = {
    pose_prompt: $('#pose-action-prompt').value.trim(),
    scene_prompt: $('#pose-scene-prompt').value.trim(),
    outfit_prompt: $('#pose-outfit-prompt').value.trim(),
  };
  const status = $('#pose-people-status');
  status.hidden = true;
  controls.disabled = $('#material-zoom-close').disabled = $('#pose-people-save').disabled = $('#pose-people-cancel').disabled = true;
  try {
    const result = await api('api/ref_pose_people', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: pose.name, label, people, ...prompts }),
    });
    const metadata = { people: result.people, label: result.label || label, ...prompts };
    const changedSections = Object.entries({ pose: 'pose_prompt', scene: 'scene_prompt', outfit: 'outfit_prompt' })
      .filter(([, field]) => (pose[field] || '') !== prompts[field]).map(([section]) => section);
    const annotation = { name: pose.name, family: pose.family, code: pose.code, metadata, changedSections };
    Object.assign(pose, metadata);
    syncPoseAnnotation(annotation);
    poseAnnotationChannel?.postMessage(annotation);
    if (state.source?.libraryRef?.library === 'pose' && state.source.libraryRef.name === pose.name) {
      Object.assign(state.source.libraryRef, metadata);
      await idbPut('source', state.source.file, null, state.source.libraryRef);
    }
    renderPoseTabs();
    renderPosesScr($('#pose-search').value || '');
    renderMaterialPoseDetail(pose);
    if (!materialZoomTrigger?.isConnected) {
      materialZoomTrigger = $$('#pose-grid [data-pose-group]').find(image =>
        image.dataset.poseGroup === pose.family + '|' + pose.code) || $('#pose-tabs [aria-pressed="true"]');
    }
    closePosePeople();
    toast('已保存姿势标注');
  } catch (error) {
    status.textContent = '保存失败：' + error.message;
    status.hidden = false;
  } finally {
    controls.disabled = $('#material-zoom-close').disabled = $('#pose-people-save').disabled = $('#pose-people-cancel').disabled = false;
  }
});

async function deletePoseView(pose) {
  await api('api/library/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ type: 'pose', name: pose.name }) });
  await clearLibraryReference('pose', pose.name);
  state.poses = state.poses.filter(ref => ref.name !== pose.name);
  state.poseCategories = [...new Set(state.poses.map(ref => ref.category))].sort();
  state.poseSuggest = [];
  renderPoseTabs();
  if (state.poseSource !== 'vnccs') renderPosesScr($('#pose-search').value || '');
  if (!materialZoomTrigger?.isConnected) materialZoomTrigger = $('#pose-tabs [aria-pressed="true"]') || $('#pose-search');
  renderPicks();
}

async function deleteAvatarReference(avatar) {
  await api('api/library/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ type: 'avatar', name: avatar.name }) });
  await clearLibraryReference('avatar', avatar.name);
  state.portraits = [];
  state.identitySuggest = [];
  state.faceswapSuggest = [];
  await loadPortraits();
  renderPicks();
  if (!materialZoomTrigger?.isConnected) materialZoomTrigger = $('#avatar-search');
}

async function clearLibraryReference(library, name) {
  const matches = material => material?.library === library && material.name === name;
  for (const draft of Object.values(state.referenceDrafts)) {
    for (const slot of ['identity', 'pose']) {
      if (matches(draft[slot])) draft[slot] = null;
    }
  }
  if (matches(state.fsIdentity)) state.fsIdentity = null;
  for (const slot of Object.keys(previousMaterials)) {
    if (matches(previousMaterials[slot])) previousMaterials[slot] = null;
  }
  for (const slot of ['source', 'composeImage3']) {
    const material = state[slot];
    if (matches(material?.libraryRef)) {
      material.libraryRef = null;
      await idbPut(slot, material.file);
    }
  }
  saveDraftRefs();
}

function renderPoseTabs() {
  const box = $('#pose-tabs');
  if (!box) return;
  box.replaceChildren();
  if (!adultUnlocked) return;
  const groups = new Map();
  for (const pose of state.poses) {
    if (!libraryItemVisible('pose', pose.family + '|' + pose.code, pose.library_scope, pose.is_mine)) continue;
    groups.set(pose.family + '|' + pose.code, pose);
  }
  for (const people of [...state.posePeopleFilter]) {
    if (![...groups.values()].some(pose => pose.people === people)) state.posePeopleFilter.delete(people);
  }
  const categories = new Map();
  for (const pose of groups.values()) {
    const category = poseCategory(pose);
    categories.set(category, (categories.get(category) || 0) + 1);
  }
  if (state.poseTab !== 'all' && !categories.has(state.poseTab)) state.poseTab = 'all';
  const peopleGroup = document.createElement('div');
  peopleGroup.className = 'pose-filter-group';
  peopleGroup.innerHTML = '<span class="facet-label">人数</span><div class="pd-categories" role="group" aria-label="筛选人数"></div>';
  const buttons = peopleGroup.querySelector('div');
  const categoryGroup = document.createElement('label');
  categoryGroup.className = 'pose-filter-group';
  categoryGroup.textContent = '姿势分类';
  const categorySelect = document.createElement('select');
  categorySelect.setAttribute('aria-label', '姿势分类');
  categorySelect.append(new Option('全部姿势 (' + groups.size + ')', 'all'));
  for (const [category, count] of [...categories].sort((a, b) => a[0].localeCompare(b[0], 'zh'))) {
    categorySelect.append(new Option(category + ' (' + count + ')', category));
  }
  categorySelect.value = state.poseTab;
  categoryGroup.append(categorySelect);
  const sync = () => {
    for (const button of buttons.children) {
      const people = button.dataset.people;
      button.setAttribute('aria-pressed', String(people ? state.posePeopleFilter.has(people) : state.posePeopleFilter.size === 0));
      if (people) {
        const count = [...groups.values()].filter(p => p.people === people && (state.poseTab === 'all' || poseCategory(p) === state.poseTab)).length;
        button.textContent = posePeopleLabels[people] + ' (' + count + ')';
      }
    }
  };
  for (const [people, label] of [['', '全部人数'], ...Object.entries(posePeopleLabels)]) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.people = people;
    button.textContent = label;
    button.onclick = () => {
      if (!people) state.posePeopleFilter.clear();
      else if (state.posePeopleFilter.has(people)) state.posePeopleFilter.delete(people);
      else state.posePeopleFilter.add(people);
      state.posePage = 1;
      sync();
      renderPosesScr($('#pose-search').value);
    };
    buttons.append(button);
  }
  categorySelect.onchange = () => {
    state.poseTab = categorySelect.value;
    state.posePage = 1;
    sync();
    renderPosesScr($('#pose-search').value);
  };
  sync();
  box.append(peopleGroup, categoryGroup);
}
function renderPosesScr(filter) {
  const box = $('#pose-grid');
  $('#pose-total').textContent = '';
  if (!adultUnlocked) {
    box.innerHTML = '<div class="empty">暂无姿势</div>';
    renderPager($('#pose-pager'), 0, 1, 18, () => {});
    return;
  }
  const f = filter.trim().toLowerCase();
  const cat = state.poseTab === 'all' ? '' : state.poseTab;
  const view = $('#pose-view').value;
  const groups = new Map();
  state.poses.forEach(p => {
    if (!libraryItemVisible('pose', p.family + '|' + p.code, p.library_scope, p.is_mine)) return;
    if (cat && poseCategory(p) !== cat) return;
    if (state.posePeopleFilter.size && !state.posePeopleFilter.has(p.people)) return;
    if (f) {
      const hay = `${poseDisplayName(p)} ${p.label} ${p.code} ${p.category} ${p.family} ${posePeopleLabels[p.people] || ''}`.toLowerCase();
      if (!hay.includes(f)) return;
    }
    const key = p.family + '|' + p.code;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(p);
  });
  let list = [...groups.entries()];
  if (view) list = list.filter(([, rows]) => rows.some(r => r.view === view));
  const totalGroups = list.length;
  $('#pose-total').textContent = `${totalGroups.toLocaleString()} 个素材`;
  const PAGE = 18;
  const pages = Math.max(1, Math.ceil(totalGroups / PAGE));
  if (state.posePage > pages) state.posePage = pages;
  const pageList = list.slice((state.posePage - 1) * PAGE, state.posePage * PAGE);
  box.innerHTML = '';
  if (!list.length) { box.innerHTML = '<div class="empty">暂无姿势</div>'; renderPager($('#pose-pager'), 0, 1, PAGE, () => {}); return; }
  const order = ['正面', '侧面', '斜侧', '俯视', '仰视'];
  const frag = document.createDocumentFragment();
  pageList.forEach(([, rows]) => {
    rows.sort((a, b) => order.indexOf(a.view) - order.indexOf(b.view));
    let curView = view || (rows.some(r => r.view === '正面') ? '正面' : rows[0].view);
    const cur = () => rows.find(r => r.view === curView) || rows[0];
    const title = poseDisplayName(rows[0]);
    const currentViewLabel = () => curView === '未标注' ? '' : curView;
    const description = () => [title, currentViewLabel()].filter(Boolean).join(' · ');
    const card = document.createElement('div');
    card.className = 'posecard';
    const img = document.createElement('img');
    img.className = 'mainimg nsfw-media';
    img.loading = 'lazy';
    img.src = 'api/ref_pose_thumb/' + encodeURIComponent(cur().name);
    img.dataset.refName = cur().name;
    img.dataset.zoomLabel = description();
    const prow = document.createElement('div');
    prow.className = 'prow';
    const people = posePeopleLabels[rows[0].people];
    if (people) {
      const badge = document.createElement('span');
      badge.className = 'badge pose-people-badge';
      badge.textContent = people;
      prow.appendChild(badge);
    }
    const name = document.createElement('div'); name.className = 'name'; name.textContent = title;
    const views = document.createElement('div'); views.className = 'views';
    rows.forEach(r => {
      const b = document.createElement('button'); b.type = 'button'; b.title = r.view;
      const im = document.createElement('img'); im.loading = 'lazy';
      im.className = 'nsfw-media';
      im.src = 'api/ref_pose_thumb/' + encodeURIComponent(r.name);
      b.appendChild(im);
      b.classList.toggle('on', r.view === curView);
      b.onclick = (e) => {
        e.stopPropagation();
        curView = r.view;
        img.src = im.src;
        img.dataset.refName = r.name;
        img.dataset.zoomLabel = [title, r.view === '未标注' ? '' : r.view].filter(Boolean).join(' · ');
        views.querySelectorAll('button').forEach(x => x.classList.remove('on'));
        b.classList.add('on');
      };
      views.appendChild(b);
    });
    const use = document.createElement('button');
    use.className = 'use';
    use.textContent = '+ 加入配方';
    const pick = () => {
      const r = cur();
      if (materialPicker?.view === 'poses') {
        selectMaterial({ ...r, label: title, view: currentViewLabel() }, 'poses');
        return;
      }
      openMaterialRecipe();
      setPoseRef({ name: r.name, label: description(), view: currentViewLabel(), category: r.category });
      toast('姿势已加入自由组合 · 图2');
      renderPicks();
    };
    use.onclick = (e) => { e.stopPropagation(); pick(); };
    enableMaterialZoomKey(img, title);
    img.dataset.poseGroup = rows[0].family + '|' + rows[0].code;
    img.setAttribute('aria-label', '查看姿势详情：' + title);
    img.onclick = () => {
      const pose = cur();
      const src = 'api/ref_pose_img/' + encodeURIComponent(pose.name);
      openMaterialZoom(src, description(), img, { pose, pick });
    };
    card.append(img, name, prow);
    if (rows.length > 1) card.appendChild(views);
    card.appendChild(use);
    addLibraryCardActions(card, 'pose', rows[0].family + '|' + rows[0].code, {
      scope: cur().library_scope,
      apply: pick, detail: () => img.click(),
      edit: cur().can_edit ? () => { img.click(); $('#material-pose-edit').click(); } : null,
      remove: cur().can_edit ? () => { img.click(); $('#material-pose-delete').click(); } : null,
    });
    frag.appendChild(card);
  });
  box.appendChild(frag);
  renderPager($('#pose-pager'), totalGroups, state.posePage, PAGE, p => {
    state.posePage = p;
    renderPosesScr(filter);
  });
}
function renderVnccsRepoButtons() {
  const box = $('#pose-repo');
  box.replaceChildren(...state.vnccsGroups.map(group => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = `${group.label} (${(group.items || []).length})`;
    button.dataset.repo = group.key;
    button.setAttribute('aria-pressed', String(state.vnccsRepo === group.key));
    button.onclick = () => {
      state.vnccsRepo = group.key;
      state.vnccsPage = 1;
      for (const item of box.children) item.setAttribute('aria-pressed', String(item === button));
      renderVnccsPoses($('#pose-search').value || '');
    };
    return button;
  }));
}
async function loadVnccsPoses() {
  const box = $('#pose-grid');
  if (!state.vnccsGroups.length) {
    box.innerHTML = '<div class="empty">加载 VNCCS 姿势库…</div>';
    try {
      const r = await api('api/poses?platform=autodl');
      state.vnccsGroups = (r.groups || []).filter(g =>
        g.key.includes('General_Poses') || g.key.includes('local_user_poses'));
    } catch (e) { state.vnccsGroups = []; }
    const prefer = state.vnccsGroups.find(g => /General_Poses/i.test(g.key)) || state.vnccsGroups[0];
    state.vnccsRepo = prefer ? prefer.key : '';
  }
  if (!state.vnccsGroups.length) {
    box.innerHTML = '<div class="empty">VNCCS 姿势库加载失败（需要 AutoDL 实例在线）</div>';
    return;
  }
  renderVnccsRepoButtons();
  renderVnccsPoses($('#pose-search').value || '');
}
function renderVnccsPoses(filter) {
  const box = $('#pose-grid');
  $('#pose-total').textContent = '';
  if (!adultUnlocked) {
    box.innerHTML = '<div class="empty">暂无姿势</div>';
    renderPager($('#pose-pager'), 0, 1, 48, () => {});
    return;
  }
  const group = state.vnccsGroups.find(g => g.key === state.vnccsRepo) || state.vnccsGroups[0];
  const f = filter.trim().toLowerCase();
  const items = ((group && group.items) || []).filter(it =>
    libraryItemVisible('pose', 'vnccs:' + it.key) && (!f || `${it.label} ${it.category}`.toLowerCase().includes(f)));
  const PAGE = 48;
  const pages = Math.max(1, Math.ceil(items.length / PAGE));
  $('#pose-total').textContent = `${items.length.toLocaleString()} 个素材`;
  if (state.vnccsPage > pages) state.vnccsPage = pages;
  box.innerHTML = '';
  if (!items.length) {
    box.innerHTML = '<div class="empty">暂无姿势</div>';
    renderPager($('#pose-pager'), 0, 1, PAGE, () => {});
    return;
  }
  const frag = document.createDocumentFragment();
  items.slice((state.vnccsPage - 1) * PAGE, state.vnccsPage * PAGE).forEach(it => {
    const d = document.createElement('div');
    d.className = 'tile';
    const q = new URLSearchParams({ repo: it.thumb.repo, cat: it.thumb.cat, name: it.thumb.name });
    if (it.thumb.local) q.set('local', '1');
    d.innerHTML = `<img class="nsfw-media" loading="lazy" src="api/pose_thumb?${q.toString()}" alt="">` +
      `<div class="cap"><b>${esc(it.label)}</b><span>${esc(it.category || '')}</span></div>` +
      `<button class="use">+ 加入配方</button>`;
    const image = d.querySelector('img');
    enableMaterialZoomKey(image, it.label);
    d.onclick = () => openMaterialZoom(image.src, it.label, image);
    const useBtn = d.querySelector('.use');
    if (useBtn) useBtn.onclick = (e) => { e.stopPropagation(); useVnccsPose(it); };
    addLibraryCardActions(d, 'pose', 'vnccs:' + it.key, {
      apply: () => useVnccsPose(it), detail: () => d.click(),
    });
    frag.appendChild(d);
  });
  box.appendChild(frag);
  renderPager($('#pose-pager'), items.length, state.vnccsPage, PAGE, p => {
    state.vnccsPage = p;
    renderVnccsPoses($('#pose-search').value || '');
  });
}
async function importVnccsRef(it) {
  const r = await api('api/pose_import', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repo: it.thumb.repo, cat: it.thumb.cat, name: it.thumb.name, local: it.thumb.local }),
  });
  if (!r.name) throw new Error('未收到素材编号');
  return { name: r.name, label: r.label || it.label, category: it.category };
}
async function useVnccsPose(it) {
  if (materialPicker?.view === 'poses') {
    await selectMaterial(it, 'poses', importVnccsRef);
    return;
  }
  try {
    toast('正在取回姿势…');
    const ref = await importVnccsRef(it);
    if (state.view !== 'poses') return;
    openMaterialRecipe();
    setPoseRef(ref);
    renderPicks();
    toast('姿势已加入自由组合 · 图2');
  } catch (e) { toast('选择失败：' + e.message); }
}
function applyPoseSource() {
  const vn = state.poseSource === 'vnccs';
  document.querySelectorAll('#pose-source-tabs button').forEach(b => {
    b.setAttribute('aria-pressed', String(b.dataset.poseSource === state.poseSource));
  });
  $('#pose-tabs').style.display = vn ? 'none' : '';
  $('#pose-view').style.display = vn ? 'none' : '';
  $('#pose-view-buttons').hidden = vn;
  $('#pose-view-buttons').closest('.pose-filter-row').classList.toggle('animation-filters', vn);
  $('#pose-upload').style.display = vn ? 'none' : '';
  const repo = $('#pose-repo');
  repo.hidden = false;
  repo.style.display = vn ? '' : 'none';
  if (vn) loadVnccsPoses();
  else loadPoses();
}
document.querySelectorAll('#pose-source-tabs button').forEach(b => b.addEventListener('click', () => {
  state.poseSource = b.dataset.poseSource;
  applyPoseSource();
}));
$('#pose-search').addEventListener('input', e => {
  if (state.poseSource === 'vnccs') { state.vnccsPage = 1; renderVnccsPoses(e.target.value); }
  else { state.posePage = 1; renderPosesScr(e.target.value); }
});
$('#pose-view').addEventListener('change', () => {
  for (const button of $$('#pose-view-buttons button')) {
    button.setAttribute('aria-pressed', String(button.dataset.view === $('#pose-view').value));
  }
  state.posePage = 1;
  renderPosesScr($('#pose-search').value || '');
});
$('#pose-view-buttons').addEventListener('click', event => {
  const button = event.target.closest('button[data-view]');
  if (!button) return;
  $('#pose-view').value = button.dataset.view;
  $('#pose-view').dispatchEvent(new Event('change'));
});

$('#avatar-upload').addEventListener('click', () => $('#avatar-upload-file').click());
$('#avatar-upload-file').addEventListener('change', async e => {
  const f = e.target.files[0];
  e.target.value = '';
  if (f) await uploadLibrary('avatar', f);
});
$('#pose-upload').addEventListener('click', () => $('#pose-upload-file').click());
$('#pose-upload-file').addEventListener('change', async e => {
  const f = e.target.files[0];
  e.target.value = '';
  if (f) await uploadLibrary('pose', f);
});
async function uploadLibrary(type, file) {
  const fd = new FormData();
  fd.append('type', type);
  fd.append('file', file);
  try {
    await api('api/library/upload', { method: 'POST', body: fd });
    toast(type === 'avatar' ? '已上传到头像库' : '已上传到姿势库');
    if (type === 'avatar') { state.portraits = []; loadPortraits(); }
    else { state.poses = []; loadPoses(); }
  } catch (e) { toast('上传失败：' + e.message); }
}

/* ---------- 提示词库 ---------- */
async function loadPrompts() {
  await ensurePromptsLoaded();
  renderPromptTabs();
  renderPrompts($('#prompt-search').value || '');
  renderQuickPrompts();
}
function renderPromptTabs() {
  const box = $('#prompt-tabs');
  const scoped = visiblePrompts().filter(p => libraryItemVisible('prompt', p.name, p.library_scope, p.is_mine));
  const available = new Set(scoped.map(p => p.category));
  const categories = state.promptCategories.filter(category => available.has(category));
  if (state.promptTab !== 'all' && !available.has(state.promptTab.slice(4))) state.promptTab = 'all';
  const add = (label, value) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.setAttribute('aria-pressed', String(state.promptTab === value));
    button.addEventListener('click', () => {
      state.promptTab = value;
      for (const category of box.children) category.setAttribute('aria-pressed', String(category === button));
      renderPrompts($('#prompt-search').value);
    });
    return button;
  };
  box.replaceChildren(add('全部 (' + scoped.length + ')', 'all'), ...categories.map(category => {
    const count = scoped.filter(p => p.category === category).length;
    return add(category + ' (' + count + ')', 'cat:' + category);
  }));
}
const SAFE_PROMPT_RE = /动漫转真人|高清化|高清修复|超分|画质提升|放大/;
function promptIsAdult(p) {
  if (typeof p?.nsfw === 'boolean') return p.nsfw;
  return !SAFE_PROMPT_RE.test(`${p?.title || ''} ${p?.category || ''}`);
}
function visiblePrompts() {
  return state.prompts.filter(p => adultUnlocked || !promptIsAdult(p));
}
function quickItemAdult(item) {
  if (item.name) {
    const p = state.prompts.find(x => x.name === item.name);
    if (p) return promptIsAdult(p);
  }
  if (videoQuickDefaults.some(x => x.label === item.label && x.text === item.text)) return false;
  return !SAFE_PROMPT_RE.test(`${item.label || ''} ${item.text || ''}`);
}
function renderPrompts(filter) {
  const term = filter.trim().toLowerCase();
  const category = state.promptTab === 'all' ? '' : state.promptTab.slice(4);
  const list = visiblePrompts().filter(p => libraryItemVisible('prompt', p.name, p.library_scope, p.is_mine) && (!category || p.category === category) && promptMatchesSearch(p, term));
  const box = $('#prompt-grid');
  $('#prompt-total').textContent = `${list.length.toLocaleString()} 条提示词`;
  box.replaceChildren(...list.map(p => createPromptCard(p, card => {
    showPromptDrawer(state.mode, true);
    return previewPromptInDrawer(p, card);
  }, true)));
  if (!list.length) {
    const empty = document.createElement('p');
    empty.className = 'pd-empty';
    empty.style.gridColumn = '1/-1';
    empty.textContent = term ? '没有匹配的提示词' : '暂无提示词';
    box.appendChild(empty);
  }
}
let promptCatalogRequest = null;
async function ensurePromptsLoaded() {
  if (state.prompts.length) return true;
  if (!promptCatalogRequest) {
    promptCatalogRequest = api('api/prompts').then(r => {
      state.prompts = r.prompts || [];
      state.promptCategories = r.categories || [];
      return true;
    }, () => false).finally(() => { promptCatalogRequest = null; });
  }
  return promptCatalogRequest;
}
const QUICK_MAX = 8;
const quickModes = {
  edit: { label: '换衣', key: 'studio.quickPrompts' },
  faceswap: { label: '换脸', key: 'studio.quickPromptsFs' },
  compose: { label: '自由组合', key: 'studio.quickPromptsCompose' },
  smart_pose: { label: '智能姿势', key: 'studio.quickPromptsSmartPose' },
  i2v: { label: '图生视频', key: 'studio.quickPromptsI2v' },
};
const videoQuickDefaults = [
  { label: '固定镜头', text: '保持固定镜头和原有构图，让主体自然地做轻微动作。' },
  { label: '缓慢推进', text: '镜头平稳地向主体缓慢推进，保持原有场景与光线连续。' },
  { label: '缓慢横移', text: '镜头平稳地从左向右缓慢移动，保持主体清晰和画面连贯。' },
];
let quickScope = 'edit';
let quickSaving = false;
function loadQuick(mode) {
  try {
    const raw = localStorage.getItem(quickModes[mode].key);
    if (raw === null) return null;
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr : null;
  } catch (e) { return null; }
}
function saveQuick(mode, list) {
  try { localStorage.setItem(quickModes[mode].key, JSON.stringify(list.slice(0, QUICK_MAX))); } catch (e) { /* 忽略 */ }
}
function forgetPromptShortcuts(name) {
  for (const mode of Object.keys(quickModes)) {
    const list = loadQuick(mode);
    if (list?.some(item => item.name === name)) saveQuick(mode, list.filter(item => item.name !== name));
  }
  for (const [mode, draft] of Object.entries(state.promptDrafts)) {
    if (draft.template?.name === name) savePromptDraft(mode, { ...draft, template: null });
  }
}
function quickLibraryPrompts(mode) {
  const categories = promptDrawerModeCategories[mode] || [];
  return visiblePrompts().filter(prompt => categories.includes(prompt.category));
}
function quickList(mode) {
  const saved = loadQuick(mode);
  if (saved) return saved;
  const matching = quickLibraryPrompts(mode);
  const preferred = matching.filter(prompt => !/预设/.test(prompt.title));
  const source = preferred.length ? preferred : matching;
  if (!source.length && mode === 'i2v') return videoQuickDefaults.slice();
  return source.slice(0, 4).map(prompt => ({ name: prompt.name, label: prompt.title }));
}
async function renderQuickPrompts() {
  const render = (boxId, mode) => {
    const box = $(boxId);
    box.querySelectorAll('.quick-chip').forEach(chip => chip.remove());
    const addButton = box.querySelector('.quick-plus');
    for (const item of quickList(mode).filter(item => adultUnlocked || !quickItemAdult(item)).slice(0, QUICK_MAX)) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'mini quick-chip';
      const label = quickLabelOf(item);
      button.textContent = label;
      button.title = label;
      button.setAttribute('aria-controls', 'quick-menu');
      button.setAttribute('aria-expanded', 'false');
      button.onclick = e => { e.stopPropagation(); openQuickMenu(item, mode, button); };
      box.insertBefore(button, addButton);
    }
  };
  const renderActive = () => {
    if (state.mode === 'faceswap') render('#quick-prompts-fs', 'faceswap');
    else render('#quick-prompts', state.mode);
  };
  renderActive();
  if (!state.prompts.length && await ensurePromptsLoaded()) renderActive();
}
function quickLabelOf(item) {
  if (item.alias) return item.alias;
  if (item.name) {
    const p = state.prompts.find(x => x.name === item.name);
    if (p) return p.title;
  }
  return item.label;
}
let quickMenuAnchor = null;
function closeQuickMenu(restoreFocus = false) {
  const anchor = quickMenuAnchor;
  quickMenuAnchor = null;
  const m = $('#quick-menu');
  m.hidden = true;
  m.replaceChildren();
  anchor?.setAttribute('aria-expanded', 'false');
  if (restoreFocus) anchor?.focus({ preventScroll: true });
}
function openQuickMenu(item, scope, anchor) {
  const m = $('#quick-menu');
  if (!m.hidden && quickMenuAnchor === anchor) {
    closeQuickMenu(true);
    return;
  }
  closeQuickMenu();
  quickMenuAnchor = anchor;
  anchor.setAttribute('aria-expanded', 'true');
  const p = item.name ? state.prompts.find(x => x.name === item.name) : null;
  const add = (text, fn, className = '') => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = text;
    button.className = className;
    button.onclick = () => { closeQuickMenu(true); fn(); };
    m.appendChild(button);
  };
  add('应用提示词', () => applyQuick(item, scope), 'quick-menu-primary');
  add('查看全文', () => previewQuickPrompt(item, scope, p));
  if (!p) add('管理快捷提示', () => openQuickManager(scope));
  m.appendChild(document.createElement('hr'));
  add('从快捷栏移除', () => {
    const list = quickList(scope);
    const i = list.findIndex(x => x.name && item.name ? x.name === item.name : (x.label === item.label && x.text === item.text));
    if (i >= 0) {
      list.splice(i, 1);
      saveQuick(scope, list);
      renderQuickPrompts().then(() => $(scope === 'faceswap' ? '#quick-add-fs' : '#quick-add').focus({ preventScroll: true }));
      toast('已移除：' + (p ? p.title : item.label));
    }
  }, 'danger');
  m.hidden = false;
  const r = anchor.getBoundingClientRect();
  const mw = m.offsetWidth, mh = m.offsetHeight;
  const left = Math.max(8, Math.min(r.left, window.innerWidth - mw - 8));
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
  m.style.left = left + 'px';
  m.style.top = top + 'px';
  m.querySelector('button').focus({ preventScroll: true });
}
document.addEventListener('click', e => {
  const m = $('#quick-menu');
  if (m && !m.hidden && !m.contains(e.target)) closeQuickMenu();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && quickMenuAnchor) closeQuickMenu(true);
});
$('#quick-menu').addEventListener('focusout', e => {
  if (quickMenuAnchor && e.relatedTarget !== quickMenuAnchor && !e.currentTarget.contains(e.relatedTarget)) closeQuickMenu();
});
window.addEventListener('resize', () => closeQuickMenu());
async function applyQuick(item, scope) {
  if (!adultUnlocked && quickItemAdult(item)) {
    if (!(await unlockAdult())) return;
  }
  if (item.name) {
    const p = state.prompts.find(x => x.name === item.name);
    if (p) { loadPrompt(p, scope); return; }
  }
  applyPromptTemplate(scope, null, item.text || '');
  revealGenerateButton();
  toast('已载入：' + quickLabelOf(item));
}
function quickHintText() {
  const n = quickList(quickScope).length;
  $('#quick-hint').textContent = `已用 ${n} / ${QUICK_MAX} 个`;
  $('#quick-fields').hidden = n >= QUICK_MAX;
  $('#quick-full-note').hidden = n < QUICK_MAX;
  $('#quick-add-btn').disabled = quickSaving || n >= QUICK_MAX || (quickSource === 'library' && $('#quick-lib').disabled);
}
function canSyncQuickItem(item) {
  return item?.text && !item.name &&
    (quickScope !== 'i2v' || !videoQuickDefaults.some(preset => preset.label === item.label && preset.text === item.text));
}
function renderQuickManagerList() {
  const box = $('#quick-list');
  const list = quickList(quickScope);
  const added = new Set(list.map(item => item.name));
  const library = quickLibraryPrompts(quickScope);
  const available = library.filter(prompt => !added.has(prompt.name));
  const select = $('#quick-lib');
  const selected = select.value;
  const placeholder = available.length ? '— 选择本板块的提示词 —'
    : library.length ? '本板块的提示词已全部加入快捷栏' : '本板块暂无库内提示词';
  select.replaceChildren(new Option(placeholder, ''), ...available.map(p => new Option(`${p.title} · ${p.category}`, p.name)));
  if (available.some(p => p.name === selected)) select.value = selected;
  select.disabled = !available.length;
  const visibleRows = list.map((item, i) => ({ item, i })).filter(({ item }) => adultUnlocked || !quickItemAdult(item));
  box.innerHTML = visibleRows.length ? visibleRows.map(({ item, i }) =>
    `<div class="quick-manager-item" role="listitem">` +
    `<div class="quick-manager-name">${esc(quickLabelOf(item))}</div>` +
    `<div class="quick-manager-actions">` +
    (canSyncQuickItem(item) ? `<button type="button" class="mini quick-sync" data-qs="${i}" title="同步到提示词库">同步到库</button>` : '') +
    `<button type="button" class="mini" data-qr="${i}" aria-label="改名" title="改名"><svg class="studio-icon" aria-hidden="true"><use href="#studio-pencil"></use></svg></button>` +
    `<button type="button" class="mini" data-qu="${i}" aria-label="上移" title="上移" ${i === 0 ? 'disabled' : ''}><svg class="studio-icon" aria-hidden="true"><use href="#studio-arrow-up"></use></svg></button>` +
    `<button type="button" class="mini" data-qd="${i}" aria-label="下移" title="下移" ${i === list.length - 1 ? 'disabled' : ''}><svg class="studio-icon" aria-hidden="true"><use href="#studio-arrow-up"></use></svg></button>` +
    `<button type="button" class="mini danger" data-qi="${i}" aria-label="移除" title="移除"><svg class="studio-icon" aria-hidden="true"><use href="#studio-trash"></use></svg></button></div></div>`).join('')
    : `<div class="hint">'还没有快捷描述'</div>`;
  const move = (i, delta) => {
    if (quickSaving) return;
    const list2 = quickList(quickScope);
    const j = i + delta;
    if (j < 0 || j >= list2.length) return;
    [list2[i], list2[j]] = [list2[j], list2[i]];
    saveQuick(quickScope, list2);
    renderQuickManagerList();
    renderQuickPrompts();
    (box.querySelector(`[data-${delta < 0 ? 'qu' : 'qd'}="${j}"]:not(:disabled)`) ||
      box.querySelector(`[data-qi="${j}"]`))?.focus();
  };
  box.querySelectorAll('[data-qu]').forEach(b => b.onclick = () => move(Number(b.dataset.qu), -1));
  box.querySelectorAll('[data-qd]').forEach(b => b.onclick = () => move(Number(b.dataset.qd), 1));
  box.querySelectorAll('[data-qr]').forEach(button => button.onclick = () => {
    if (quickSaving) return;
    const index = Number(button.dataset.qr);
    renderQuickManagerList();
    openQuickRename(index);
  });
  box.querySelectorAll('[data-qs]').forEach(b => b.onclick = () => {
    const list = quickList(quickScope);
    const index = Number(b.dataset.qs);
    if (canSyncQuickItem(list[index])) syncQuickItem(list, list[index], index);
  });
  box.querySelectorAll('[data-qi]').forEach(b => b.onclick = () => {
    if (quickSaving) return;
    const list2 = quickList(quickScope);
    list2.splice(Number(b.dataset.qi), 1);
    saveQuick(quickScope, list2);
    renderQuickManagerList();
    renderQuickPrompts();
    quickHintText();
    (box.querySelectorAll('[data-qi]')[Math.min(Number(b.dataset.qi), list2.length - 1)] ||
      (quickSource === 'custom' ? $('#quick-label') : $('#quick-lib:not(:disabled)')) ||
      $('[data-quick-source="custom"]')).focus();
  });
}
function openQuickRename(index) {
  const list = quickList(quickScope);
  const item = list[index];
  const row = $('#quick-list [data-qr="' + index + '"]')?.closest('.quick-manager-item');
  if (!item || !row) return;
  const form = document.createElement('form');
  form.className = 'quick-rename-form';
  form.innerHTML = '<input aria-label="快捷描述名称" required><button type="submit" class="mini quick-rename-save">保存</button>' +
    '<button type="button" class="mini">取消</button>';
  const input = form.querySelector('input');
  input.value = quickLabelOf(item);
  const finish = () => {
    renderQuickManagerList();
    $('#quick-list [data-qr="' + index + '"]')?.focus();
  };
  input.addEventListener('input', () => input.setCustomValidity(''));
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (quickSaving) return;
    const alias = input.value.trim();
    if (!alias) {
      input.setCustomValidity('请填写快捷描述名称');
      input.reportValidity();
      return;
    }
    list[index] = { ...item, alias };
    saveQuick(quickScope, list);
    renderQuickPrompts();
    finish();
  });
  form.lastElementChild.addEventListener('click', finish);
  form.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    finish();
  });
  row.replaceChildren(form);
  input.focus();
  input.select();
}
async function openQuickManager(scope) {
  quickScope = scope;
  await ensurePromptsLoaded();
  if ($('#quick-modal').open || state.mode !== scope) return;
  $('#quick-heading').textContent = quickModes[scope].label + ' · 管理快捷描述';
  $('#quick-lib').value = '';
  $('#quick-label').value = '';
  $('#quick-text').value = '';
  renderQuickManagerList();
  setQuickSource(quickLibraryPrompts(scope).length ? 'library' : 'custom');
  $('#quick-modal').showModal();
  $('.quick-manager-body').scrollTop = 0;
}
let quickSource = 'library';
function quickManagerStatus(message, warning = false) {
  const status = $('#quick-manager-status');
  status.textContent = message;
  status.className = warning ? 'hint warn' : 'hint';
  status.hidden = !message;
}
function setQuickSource(source) {
  if (quickSaving) return;
  quickSource = source;
  const custom = source === 'custom';
  $('#quick-library-field').hidden = custom;
  $('#quick-custom-field').hidden = !custom;
  $('#quick-label-heading').textContent = custom ? '快捷名称' : '快捷名称（选填）';
  $('#quick-label').placeholder = custom ? '给这条描述起个名字' : '默认使用提示词名称';
  quickManagerStatus('');
  $$('[data-quick-source]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.quickSource === source));
  });
  quickHintText();
}
async function syncQuickItem(list, item, index = list.length) {
  if (quickSaving) return;
  quickSaving = true;
  quickHintText();
  $('#quick-label').disabled = $('#quick-text').disabled = true;
  quickManagerStatus('正在保存到提示词库…');
  const existing = index < list.length;
  try {
    const prompt = {};
    await savePromptDetails(prompt, {
      title: item.label, text: item.text, description: '',
      category: promptDrawerModeCategories[quickScope][0], generation_preset: 'keep',
    });
    list[index] = { name: prompt.name, label: item.label, alias: item.alias };
    saveQuick(quickScope, list);
    if (!existing) {
      $('#quick-label').value = '';
      $('#quick-text').value = '';
    }
    renderQuickManagerList();
    renderQuickPrompts();
    quickManagerStatus(existing ? '已同步到提示词库' : '已添加到快捷栏和提示词库');
  } catch (error) {
    quickManagerStatus('同步失败：' + error.message, true);
  } finally {
    quickSaving = false;
    $('#quick-label').disabled = $('#quick-text').disabled = false;
    quickHintText();
  }
}
function addQuick() {
  if (quickSaving) return;
  const libName = $('#quick-lib').value;
  const label = $('#quick-label').value.trim();
  const text = $('#quick-text').value.trim();
  let item;
  if (quickSource === 'library') {
    if (!libName) { quickManagerStatus('请选择一条提示词', true); $('#quick-lib').focus(); return; }
    const p = state.prompts.find(x => x.name === libName);
    if (!p) return;
    item = { name: p.name, label: p.title, alias: label || undefined };
  } else {
    if (!label) { quickManagerStatus('请填写快捷名称', true); $('#quick-label').focus(); return; }
    if (!text) { quickManagerStatus('请填写提示词内容', true); $('#quick-text').focus(); return; }
    item = { label, text };
  }
  const list = quickList(quickScope);
  if (list.length >= QUICK_MAX) return;
  if (list.some(existing => item.name ? existing.name === item.name : !existing.name && existing.label === item.label)) {
    quickManagerStatus('这条快捷描述已存在', true);
    return;
  }
  if (!item.name) {
    syncQuickItem(list, item);
    return;
  }
  list.push(item);
  saveQuick(quickScope, list);
  renderQuickManagerList();
  renderQuickPrompts();
  quickHintText();
  $('#quick-lib').value = '';
  $('#quick-label').value = '';
  $('#quick-text').value = '';
  quickManagerStatus('已添加');
}
$('#quick-add').addEventListener('click', () => openQuickManager(state.mode));
$('#quick-add-fs').addEventListener('click', () => openQuickManager('faceswap'));
$$('[data-quick-source]').forEach(button => button.addEventListener('click', () => setQuickSource(button.dataset.quickSource)));
$('#quick-add-btn').addEventListener('click', addQuick);
$('#quick-close').addEventListener('click', () => { if (!quickSaving) $('#quick-modal').close(); });
$('#quick-modal').addEventListener('cancel', event => { if (quickSaving) event.preventDefault(); });
$('#quick-modal').addEventListener('click', event => {
  if (quickSaving || event.target !== $('#quick-modal')) return;
  const bounds = event.target.getBoundingClientRect();
  if (event.clientX < bounds.left || event.clientX > bounds.right ||
      event.clientY < bounds.top || event.clientY > bounds.bottom) event.target.close();
});
const promptPresetLabels = { fast: '快速模式', enhanced: '加强模式' };

function promptPresetValue(prompt) {
  const value = prompt.effective_generation_preset || prompt.generation_preset;
  if (['keep', 'fast', 'enhanced'].includes(value)) return value;
  return prompt.category === '自由组合' && (prompt.title || '').trim() !== '组合' ? 'enhanced' : 'keep';
}

function updatePromptPresetFields(prompt, response) {
  for (const field of ['generation_preset', 'effective_generation_preset']) {
    if (typeof response[field] === 'string') prompt[field] = response[field];
  }
}

async function applyPromptGenerationPreset(prompt, mode) {
  const preset = prompt?.effective_generation_preset;
  const label = promptPresetLabels[preset];
  if (!label || (mode !== 'edit' && mode !== 'compose')) return '';
  while (loraLoading && loraLoadRequest) await loraLoadRequest;
  if (state.mode !== mode) return '';
  return applyAdvPreset(preset) ? ' · 已切换到' + label : ' · ' + label + '当前不可用';
}

function applyPromptTemplate(mode, p, text, negative) {
  if (mode === 'compose' || mode === 'smart_pose') {
    if (negative == null) {
      const legacy = splitComposePrompt(text);
      if (legacy.negative) text = legacy.positive;
      negative = legacy.negativeText;
    }
    if (state.mode === mode) saveComposeNegative(negative, mode);
    else localStorage.setItem(referenceNegativeKey(mode), negative);
  }
  const template = p?.name ? { name: p.name, title: p.title, text } : null;
  const next = mode === 'compose'
    ? withComposeOptions(text, splitComposeOptions(state.promptDrafts.compose?.text ?? '').options)
    : { text };
  savePromptDraft(mode, { template, ...next });
  if (state.mode === mode) {
    modePromptInput(mode).value = next.text;
    if (mode === 'compose') renderComposeOptions();
    updateHint();
  }
}
function promptTemplateLabel(mode, text) {
  const t = state.promptDrafts[mode]?.template;
  if (!t) return '';
  return (text || '').trim() === (t.text || '').trim() ? t.title : t.title + '（已修改）';
}
async function applyLoadedPrompt(p, text, targetMode = null, negative) {
  const mode = targetMode || Object.keys(promptDrawerModeCategories)
    .find(key => promptDrawerModeCategories[key].includes(p.category)) || state.mode;
  applyPromptTemplate(mode, p, text, negative);
  if (mode !== state.mode) setMode(mode, p.generation_preset !== 'keep');
  const preset = await applyPromptGenerationPreset(p, mode);
  showView('workbench');
  revealGenerateButton();
  toast('已载入：' + p.title + preset);
}
async function loadPrompt(p, targetMode = null) {
  try {
    const response = await api('api/prompts/' + encodeURIComponent(p.name));
    updatePromptPresetFields(p, response);
    await applyLoadedPrompt(p, response.text || '', targetMode, response.negative);
  } catch (e) { toast('载入失败：' + e.message); }
}
async function savePromptDetails(p, fields) {
  const { title, category, description, text } = fields;
  const creating = !p.name;
  const payload = creating ? { ...fields, create_only: true } : { name: p.name, ...fields };
  const saved = await api('api/prompts', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload) });
  if (creating && !saved.name) throw new Error('服务器未返回提示词编号');
  if (creating) p.name = saved.name;
  p.title = saved.title ?? title;
  p.category = saved.category ?? category;
  p.description = saved.description ?? description;
  updatePromptPresetFields(p, saved);
  p.preview = (saved.text ?? text).replace(/\s+/g, ' ').trim().slice(0, 180);
  if (creating) state.prompts.push(p);
  state.promptCategories = [...new Set(state.prompts.map(prompt => prompt.category))].sort();
}

async function savePromptExample(p, file) {
  const form = new FormData();
  form.append('name', p.name);
  form.append('file', file);
  const result = await api('api/prompts/example', { method: 'POST', body: form });
  p.example = result.url + '?v=' + Date.now();
}

$('#prompt-search').addEventListener('input', e => renderPrompts(e.target.value));

/* ---------- 工作台提示词抽屉 ---------- */
const promptDrawer = $('#prompt-drawer');
const promptDrawerLabels = { edit: '提示词', faceswap: '提示词', compose: '提示词', smart_pose: '提示词', i2v: '提示词' };
const promptDrawerModeCategories = {
  edit: ['换衣', '改图'],
  faceswap: ['换脸'],
  compose: ['自由组合', '文生图'],
  smart_pose: ['智能姿势'],
  i2v: ['图生视频', '视频'],
};
let promptDrawerMode = 'compose';
let promptDrawerFromCatalog = false;
let promptDrawerCategory = '';
let promptDrawerSelection = null;
let promptDrawerLastCard = null;
let promptDrawerRequest = null;
let promptDrawerCatalogReady = false;
let promptDrawerReviewMode = false;

function promptMatchesSearch(prompt, term) {
  return [prompt.title, prompt.category, prompt.description, prompt.preview]
    .some(value => String(value || '').toLowerCase().includes(term));
}

function createPromptCard(p, onOpen, withActions = false) {
  const card = document.createElement(withActions ? 'div' : 'button');
  if (withActions) {
    card.tabIndex = 0;
    card.addEventListener('keydown', event => {
      if (event.target === card && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); card.click(); }
    });
  } else card.type = 'button';
  card.className = 'pd-template';
  card.dataset.promptName = p.name;
  const thumbnail = p.example
    ? '<img class="nsfw-media" loading="lazy" src="' + esc(p.example) + '" alt="">'
    : '<img class="artcat-placeholder" loading="lazy" src="/static/img/artcat-placeholder.png" alt="">';
  const nsfwBadge = (() => {
    if (currentUser?.role !== 'admin') return '';
    if (p.nsfw === true) return '<span class="pd-card-badge" style="background:#fde4e4;color:#a32626">无审查</span>';
    if (p.nsfw === false) return '<span class="pd-card-badge" style="background:#dcf3e4;color:#1f6b3c">常规</span>';
    return '<span class="pd-card-badge">未标记</span>';
  })();
  card.innerHTML = '<span class="pd-card-media">' + thumbnail + '</span>' +
    '<span class="pd-card-body"><span class="pd-card-title">' + esc(p.title) + nsfwBadge + '</span>' +
    '<span class="pd-card-category">' + esc(p.category) + '</span><svg class="studio-icon" aria-hidden="true"><use href="#studio-chevron-right"></use></svg></span>';
  card.addEventListener('click', () => onOpen(card));
  if (withActions) {
    const canEdit = p.can_edit === true || (p.can_edit === undefined && currentUser?.role === 'admin');
    addLibraryCardActions(card, 'prompt', p.name, {
      scope: p.library_scope,
      detail: () => onOpen(card),
      apply: () => loadPrompt(p, 'compose'),
      edit: canEdit ? async () => { await onOpen(card); $('#prompt-drawer-edit').click(); } : null,
      remove: canEdit ? async () => { await onOpen(card); $('#prompt-drawer-edit').click(); $('#pd-edit-delete').click(); } : null,
    });
  }
  return card;
}

function renderPromptDrawerCards() {
  if (!promptDrawerCatalogReady) return;
  const term = $('#prompt-drawer-search').value.trim().toLowerCase();
  const rows = visiblePrompts().filter(p => (!promptDrawerCategory || p.category === promptDrawerCategory) && promptMatchesSearch(p, term));
  const grid = $('#prompt-drawer-grid');
  const cards = rows.map(p => createPromptCard(p, card => previewPromptInDrawer(p, card)));
  grid.replaceChildren(...cards);
  $('#prompt-drawer-count').textContent = rows.length + ' 条提示词';
  $('#prompt-drawer-message').textContent = term || promptDrawerCategory ? '没有匹配的提示词' : '暂无提示词';
  $('#prompt-drawer-empty').hidden = rows.length > 0;
}

function renderPromptDrawerCategories() {
  const categories = ['', ...state.promptCategories];
  if (!categories.includes(promptDrawerCategory)) promptDrawerCategory = '';
  const box = $('#prompt-drawer-cats');
  box.replaceChildren(...categories.map(category => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = category || '全部';
    button.setAttribute('aria-pressed', String(category === promptDrawerCategory));
    button.addEventListener('click', () => {
      promptDrawerCategory = category;
      for (const chip of box.children) chip.setAttribute('aria-pressed', String(chip === button));
      $('#prompt-drawer-scroll').scrollTop = 0;
      renderPromptDrawerCards();
    });
    return button;
  }));
}

async function loadPromptDrawerCatalog() {
  promptDrawerCatalogReady = false;
  $('#prompt-drawer-add').disabled = true;
  $('#prompt-drawer-count').textContent = '正在加载提示词…';
  $('#prompt-drawer-retry').hidden = true;
  $('#prompt-drawer-empty').hidden = true;
  $('#prompt-drawer-grid').replaceChildren();
  $('#prompt-drawer-cats').replaceChildren();
  const ready = await ensurePromptsLoaded();
  if (!promptDrawer.open) return;
  $('#prompt-drawer-add').disabled = false;
  promptDrawerCatalogReady = ready;
  if (currentUser?.role === 'admin') {
    $('#prompt-drawer-review').hidden = false;
    loadPromptReviewCount();
  } else {
    $('#prompt-drawer-review').hidden = true;
  }
  if (ready) {
    const preferred = promptDrawerModeCategories[promptDrawerMode] || [];
    promptDrawerCategory = preferred.find(category => state.promptCategories.includes(category)) || '';
    renderPromptDrawerCategories();
    renderPromptDrawerCards();
    $('#prompt-drawer-cats button[aria-pressed="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  } else {
    $('#prompt-drawer-count').textContent = '';
    $('#prompt-drawer-message').textContent = '提示词库加载失败';
    $('#prompt-drawer-empty').hidden = false;
    $('#prompt-drawer-retry').hidden = false;
  }
}

function showPromptDrawerList() {
  promptDrawerRequest?.abort();
  promptDrawerSelection = null;
  promptDrawerReviewMode = false;
  $('#prompt-drawer-detail').hidden = true;
  $('#prompt-drawer-list').hidden = false;
  $('#prompt-drawer-add').hidden = false;
  promptDrawerLastCard?.focus({ preventScroll: true });
}

function setDrawerExample(p, imageId, frameId) {
  const image = $(imageId);
  image.classList.remove('revealed');
  if (p.example) image.src = p.example;
  else image.removeAttribute('src');
  $(frameId).hidden = !p.example;
}

const PROMPT_STATUS_LABELS = {
  draft: '仅自己可见',
  pending: '待审核',
  approved: '已公开',
  rejected: '已驳回',
};

function paintPromptReviewState(p) {
  const bar = $('#prompt-drawer-review-bar');
  const state = $('#prompt-drawer-review-state');
  const note = $('#prompt-drawer-review-note');
  const status = p?.status;
  // 管理员的公共条目（owner_id 为空）没有审核流程，不显示状态条
  const show = Boolean(p?.name) && Boolean(status) && (p.owner_id != null || status === 'pending');
  bar.hidden = !show;
  if (!show) {
    note.hidden = true;
    return;
  }
  state.textContent = PROMPT_STATUS_LABELS[status] || status;
  state.dataset.state = status;
  const text = (p.review_note || '').trim();
  note.hidden = !text;
  note.textContent = text ? '驳回理由：' + text : '';
}

function updatePromptDrawerHeader(p) {
  $('#prompt-drawer-name').textContent = p.title;
  paintPromptReviewState(p);
  $('#prompt-drawer-tag').textContent = p.category;
  const description = $('#prompt-drawer-description');
  description.textContent = (p.description || '').trim();
  description.hidden = !description.textContent;
  const preset = $('#prompt-drawer-generation-preset');
  const label = promptPresetLabels[p.effective_generation_preset];
  preset.hidden = !label;
  preset.textContent = label ? '默认生成模式 · ' + label : '';
}

function showPromptDrawerDetail(p, card = null) {
  promptDrawerRequest?.abort();
  promptDrawerSelection = null;
  promptDrawerLastCard = card;
  const apply = $('#prompt-drawer-apply');
  const body = $('#prompt-drawer-body');
  apply.disabled = true;
  body.textContent = '正在加载提示词…';
  $('#prompt-drawer-negative').hidden = true;
  updatePromptDrawerHeader(p);
  $('#prompt-drawer-back').hidden = !card;
  $('#prompt-drawer-add').hidden = true;
  showPromptDrawerEditor(false);
  setDrawerEditStatus('');
  $('#prompt-drawer-edit').hidden = true;
  setDrawerExample(p, '#prompt-drawer-image', '#prompt-drawer-figure');
  $('#prompt-drawer-image').alt = p.title + '示例图';
  $('#prompt-drawer-list').hidden = true;
  $('#prompt-drawer-detail').hidden = false;
  $('#prompt-drawer-detail-scroll').scrollTop = 0;
  $('#prompt-drawer-name').focus({ preventScroll: true });
}

function setPromptDrawerText(p, text, negative) {
  if (negative == null) {
    const legacy = splitComposePrompt(text);
    if (legacy.negative) text = legacy.positive;
    negative = legacy.negativeText;
  }
  $('#prompt-drawer-body').textContent = text || '（空）';
  $('#prompt-drawer-negative-body').textContent = negative || '未设置';
  $('#prompt-drawer-negative').hidden = false;
  promptDrawerSelection = { prompt: p, text, negative };
  $('#prompt-drawer-apply').disabled = false;
  $('#prompt-drawer-edit').hidden = !p.name;
  // 只有本人或管理员才能编辑；普通用户看别人的公开条目不该看到这个按钮
  const canEdit = Boolean(p.name) && (p.can_edit === true ||
    (p.can_edit === undefined && currentUser?.role === 'admin'));
  $('#prompt-drawer-edit').hidden = !canEdit;
  $('#prompt-drawer-submit').hidden = !(p.can_submit === true);
  $('#prompt-drawer-withdraw').hidden = !(p.can_submit === undefined ? false : p.status === 'pending' && p.is_mine === true);
  const reviewing = Boolean(promptDrawerReviewMode) && Boolean(p.name);
  $('#prompt-review-approve').hidden = !reviewing;
  $('#prompt-review-reject').hidden = !reviewing;
}

function setPromptReviewBusy(busy) {
  for (const id of ['#prompt-drawer-submit', '#prompt-drawer-withdraw',
                    '#prompt-review-approve', '#prompt-review-reject', '#prompt-drawer-edit']) {
    const el = $(id);
    if (el) el.disabled = busy;
  }
}

async function submitPromptForReview(name, withdraw) {
  setPromptReviewBusy(true);
  try {
    await api('api/prompts/' + (withdraw ? 'withdraw' : 'submit'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    toast(withdraw ? '已撤回申请，退回草稿' : '已提交审核，等待管理员处理');
    await refreshPromptAfterReviewChange(name);
  } catch (error) {
    toast((withdraw ? '撤回失败：' : '提交失败：') + error.message, 'warn');
  } finally {
    setPromptReviewBusy(false);
  }
}

async function refreshPromptAfterReviewChange(name) {
  loadPrompts();
  promptCatalogRequest = null;
  if (promptDrawerReviewMode) {
    await loadPromptReviewQueue();
    showPromptDrawerList();
    return;
  }
  const all = await ensurePromptsLoaded();
  const fresh = all && visiblePrompts().find(p => p.name === name);
  if (fresh) {
    await previewPromptInDrawer(fresh);
  } else {
    showPromptDrawerList();
    renderPromptDrawerCards();
  }
}

async function previewPromptInDrawer(p, card) {
  showPromptDrawerDetail(p, card);
  const request = new AbortController();
  promptDrawerRequest = request;
  try {
    const r = await api('api/prompts/' + encodeURIComponent(p.name), { signal: request.signal });
    if (request.signal.aborted || !promptDrawer.open) return;
    updatePromptPresetFields(p, r);
    updatePromptDrawerHeader(p);
    setPromptDrawerText(p, r.text || '', r.negative);
  } catch (e) {
    if (!request.signal.aborted && promptDrawer.open) {
      $('#prompt-drawer-body').textContent = card ? '读取失败，请返回列表重试。' : '读取失败，请关闭后重试。';
    }
  }
}

function showPromptDrawer(mode, fromCatalog = false) {
  promptDrawerMode = mode;
  promptDrawerFromCatalog = fromCatalog;
  $('#prompt-drawer-destination').hidden = fromCatalog;
  $('#prompt-drawer-target').textContent = promptDrawerLabels[mode] || '提示词';
  promptDrawer.showModal();
}

function openPromptDrawer() {
  promptDrawerLastCard = null;
  $('#prompt-drawer-search').value = '';
  showPromptDrawerList();
  showPromptDrawer(state.mode);
  $('#prompt-drawer-title').focus({ preventScroll: true });
  loadPromptDrawerCatalog();
}

function previewQuickPrompt(item, scope, p) {
  showPromptDrawer(scope);
  if (p) {
    previewPromptInDrawer(p);
  } else {
    const custom = { title: quickLabelOf(item), category: '自定义' };
    showPromptDrawerDetail(custom);
    setPromptDrawerText(custom, item.text || '');
  }
}

const promptDrawerEditor = $('#prompt-drawer-editor');
let promptDrawerEditingBusy = false;
let promptDrawerCreating = false;
let promptDrawerNewExample = null;
let promptDrawerPresetChosen = false;

function setDrawerEditStatus(message, stateClass = '') {
  const status = $('#pd-edit-status');
  status.textContent = message;
  status.className = ('hint ' + stateClass).trim();
  status.hidden = !message;
}

function showPromptDrawerEditor(editing) {
  promptDrawerEditor.hidden = !editing;
  $('#prompt-drawer-detail').setAttribute('aria-labelledby', editing ? 'pd-editor-heading' : 'prompt-drawer-name');
  $('#prompt-drawer-detail-scroll').hidden = editing;
  $('#pd-preview-actions').hidden = editing;
  $('#pd-edit-actions').hidden = !editing;
  $('#prompt-drawer-close').setAttribute('aria-label', editing ? (promptDrawerCreating ? '取消新增' : '取消编辑') : '关闭提示词库');
}

function setDrawerEditorBusy(busy) {
  promptDrawerEditingBusy = busy;
  $('#pd-editor-fields').disabled = busy;
  $('#pd-edit-cancel').disabled = busy;
  $('#pd-edit-save').disabled = busy;
  $('#pd-edit-delete').disabled = busy;
  $('#prompt-drawer-close').disabled = busy;
}

function refreshDrawerCard(p) {
  if (promptDrawerFromCatalog || !promptDrawerLastCard || !promptDrawerCatalogReady) return;
  renderPromptDrawerCategories();
  renderPromptDrawerCards();
  promptDrawerLastCard = $$('#prompt-drawer-grid .pd-template').find(card => card.dataset.promptName === p.name)
    || $('#prompt-drawer-search');
}

function finishDrawerEdit(message = '') {
  if (promptDrawerCreating) {
    promptDrawerCreating = false;
    promptDrawerNewExample = null;
    showPromptDrawerEditor(false);
    setDrawerEditStatus('');
    if (promptDrawerFromCatalog) promptDrawer.close();
    else {
      showPromptDrawerList();
      $('#prompt-drawer-add').focus({ preventScroll: true });
    }
    return;
  }
  showPromptDrawerEditor(false);
  setDrawerEditStatus(message, 'ok');
  $('#prompt-drawer-edit').focus({ preventScroll: true });
}

function openDrawerPromptEditor(p = null, text = '', negative = '') {
  if (promptDrawerEditingBusy) return;
  promptDrawerCreating = !p;
  promptDrawerNewExample = null;
  promptDrawerPresetChosen = false;
  const catalogCategory = state.promptTab.startsWith('cat:') ? state.promptTab.slice(4) : '自由组合';
  const category = p?.category || (promptDrawerFromCatalog ? catalogCategory :
    promptDrawerCategory || promptDrawerModeCategories[promptDrawerMode]?.[0] || '其他');
  $('#pd-editor-heading').textContent = p ? '编辑提示词' : '新增提示词';
  $('#pd-edit-title').value = p?.title || '';
  $('#pd-edit-title').setCustomValidity('');
  $('#pd-edit-description').value = p?.description || '';
  $('#pd-edit-generation-preset').value = promptPresetValue(p || { category });
  $('#pd-edit-text').value = text;
  $('#pd-edit-negative').value = negative;
  // 成人标记：只有管理员能改（后端也校验）
  const nsfwField = $('#pd-nsfw-field');
  const canSetNsfw = currentUser?.role === 'admin';
  nsfwField.hidden = !canSetNsfw;
  if (canSetNsfw) {
    const val = p?.nsfw;
    $('#pd-edit-nsfw').value = val === true ? '1' : val === false ? '0' : '';
    const hint = $('#pd-nsfw-hint');
    hint.textContent = p?.nsfw_source === 'guess'
      ? '当前未标记，按关键词猜：容易误判。建议逐条确认。'
      : '仅管理员可设。未标记时系统靠关键词猜，容易误判（只有少数安全词才判为常规）。';
  }
  const categories = [...new Set([...state.promptCategories, category])];
  const categorySelect = $('#pd-edit-category');
  categorySelect.replaceChildren(...categories.map(name => new Option(name, name)), new Option('＋ 新建分类…', ''));
  categorySelect.value = category;
  $('#pd-new-category').value = '';
  updateDrawerNewCategory();
  $('#pd-edit-file').value = '';
  $('#pd-edit-delete').hidden = !promptDrawerFromCatalog || !p?.name;
  $('#pd-edit-example-remove').hidden = !promptDrawerFromCatalog || !p?.example;
  $('#pd-edit-example-pick').textContent = p ? (p.example ? '更换并保存示例图' : '上传并保存示例图') : '选择示例图';
  setDrawerExample(p || {}, '#pd-edit-image', '#pd-edit-picture');
  setDrawerEditStatus('');
  $('#prompt-drawer-list').hidden = true;
  $('#prompt-drawer-detail').hidden = false;
  $('#prompt-drawer-add').hidden = true;
  showPromptDrawerEditor(true);
  promptDrawerEditor.scrollTop = 0;
  $('#pd-edit-title').focus({ preventScroll: true });
}

$('#prompt-drawer-add').addEventListener('click', () => openDrawerPromptEditor());

/* ---- 管理员审核队列 ---- */
let promptReviewRows = [];

async function loadPromptReviewCount() {
  try {
    const data = await api('api/prompt-review/pending');
    const count = (data.pending || []).length;
    $('#prompt-drawer-review-count').textContent = String(count);
    $('#prompt-drawer-review').hidden = count === 0;
  } catch (error) {
    $('#prompt-drawer-review').hidden = true;
  }
}

async function loadPromptReviewQueue() {
  const grid = $('#prompt-drawer-grid');
  $('#prompt-drawer-count').textContent = '正在加载待审核…';
  $('#prompt-drawer-empty').hidden = true;
  grid.replaceChildren();
  try {
    const data = await api('api/prompt-review/pending');
    promptReviewRows = data.pending || [];
    $('#prompt-drawer-review-count').textContent = String(promptReviewRows.length);
    const cards = promptReviewRows.map(row => {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'pd-template';
      card.dataset.promptName = row.name;
      card.innerHTML = '<span class="pd-card-media"><img class="artcat-placeholder" loading="lazy" src="/static/img/artcat-placeholder.png" alt=""></span>' +
        '<span class="pd-card-body"><span class="pd-card-title">' + esc(row.title) +
        '<span class="pd-card-badge">待审</span></span>' +
        '<span class="pd-card-category">' + esc(row.category) +
        (row.owner ? ' · ' + esc(row.owner) : '') + '</span></span>';
      card.addEventListener('click', () => previewReviewItem(row, card));
      return card;
    });
    grid.replaceChildren(...cards);
    $('#prompt-drawer-count').textContent = promptReviewRows.length + ' 条待审核';
    $('#prompt-drawer-message').textContent = '暂时没有待审核的提示词';
    $('#prompt-drawer-empty').hidden = promptReviewRows.length > 0;
  } catch (error) {
    $('#prompt-drawer-count').textContent = '';
    $('#prompt-drawer-message').textContent = '待审核列表加载失败：' + error.message;
    $('#prompt-drawer-empty').hidden = false;
  }
}

async function previewReviewItem(row, card) {
  showPromptDrawerDetail({ ...row, name: row.name }, card);
  $('#prompt-drawer-apply').disabled = true;
  $('#prompt-drawer-body').textContent = row.preview || '（空）';
  $('#prompt-drawer-negative').hidden = true;
  $('#prompt-drawer-edit').hidden = false;   // 管理员可先改再批
  $('#prompt-drawer-submit').hidden = true;
  $('#prompt-drawer-withdraw').hidden = true;
  $('#prompt-review-approve').hidden = false;
  $('#prompt-review-reject').hidden = false;
  const bar = $('#prompt-drawer-review-bar');
  bar.hidden = false;
  const state = $('#prompt-drawer-review-state');
  state.textContent = '待审核' + (row.owner ? ' · 提交人 ' + row.owner : '');
  state.dataset.state = 'pending';
  $('#prompt-drawer-review-note').hidden = true;
  promptDrawerSelection = { prompt: { ...row }, text: row.preview, negative: '' };
}

async function decidePromptReview(action) {
  const row = promptDrawerSelection?.prompt;
  if (!row?.name) return;
  let note = '';
  if (action === 'reject') {
    note = (prompt('驳回理由（可选，会展示给作者）：') || '').trim();
    if (note === null) return;
  } else if (!confirm('确认通过并公开「' + (row.title || row.name) + '」？所有用户都能看到。')) {
    return;
  }
  setPromptReviewBusy(true);
  try {
    await api('api/prompt-review/decide', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: row.name, action, note }),
    });
    toast(action === 'approve' ? '已通过并公开' : '已驳回');
    loadPrompts();
    await loadPromptReviewQueue();
    showPromptDrawerList();
  } catch (error) {
    toast('操作失败：' + error.message, 'warn');
  } finally {
    setPromptReviewBusy(false);
  }
}

$('#prompt-review-approve').addEventListener('click', () => decidePromptReview('approve'));
$('#prompt-review-reject').addEventListener('click', () => decidePromptReview('reject'));
$('#prompt-drawer-submit').addEventListener('click', () => {
  const p = promptDrawerSelection?.prompt;
  if (p?.name) submitPromptForReview(p.name, false);
});
$('#prompt-drawer-withdraw').addEventListener('click', () => {
  const p = promptDrawerSelection?.prompt;
  if (p?.name) submitPromptForReview(p.name, true);
});
$('#prompt-drawer-review').addEventListener('click', async () => {
  promptDrawerReviewMode = true;
  promptDrawerCategory = '';
  promptDrawerLastCard = null;
  $('#prompt-drawer-search').value = '';
  $('#prompt-drawer-detail').hidden = true;
  $('#prompt-drawer-list').hidden = false;
  await loadPromptReviewQueue();
});
$('#prompt-new').addEventListener('click', () => {
  showPromptDrawer(state.mode, true);
  openDrawerPromptEditor();
});
$('#prompt-drawer-edit').addEventListener('click', () => {
  const selection = promptDrawerSelection;
  if (selection?.prompt.name) openDrawerPromptEditor(selection.prompt, selection.text, selection.negative);
});

function updateDrawerCreatePreset() {
  if (!promptDrawerCreating || promptDrawerPresetChosen) return;
  $('#pd-edit-generation-preset').value = promptPresetValue({
    title: $('#pd-edit-title').value,
    category: $('#pd-edit-category').value || $('#pd-new-category').value.trim(),
  });
}
function updateDrawerNewCategory() {
  const creating = $('#pd-edit-category').value === '';
  const field = $('#pd-new-category');
  $('#pd-new-category-field').hidden = !creating;
  field.required = creating;
  field.setCustomValidity('');
  if (creating) field.focus();
}

$('#pd-edit-category').addEventListener('change', () => {
  updateDrawerNewCategory();
  updateDrawerCreatePreset();
});
$('#pd-edit-generation-preset').addEventListener('change', () => { promptDrawerPresetChosen = true; });
for (const id of ['#pd-new-category', '#pd-edit-title']) {
  $(id).addEventListener('input', e => {
    e.target.setCustomValidity('');
    updateDrawerCreatePreset();
  });
}
$('#pd-edit-cancel').addEventListener('click', () => finishDrawerEdit());
promptDrawerEditor.addEventListener('submit', async e => {
  e.preventDefault();
  const creating = promptDrawerCreating;
  const p = creating ? {} : promptDrawerSelection?.prompt;
  if (!p || promptDrawerEditingBusy) return;
  const titleInput = $('#pd-edit-title');
  const title = titleInput.value.trim();
  if (!title) {
    titleInput.setCustomValidity('请填写标题');
    titleInput.reportValidity();
    return;
  }
  const newCategory = $('#pd-new-category');
  const category = $('#pd-edit-category').value || newCategory.value.trim();
  if (!category) {
    newCategory.setCustomValidity('请填写新分类名称');
    newCategory.reportValidity();
    return;
  }
  const description = $('#pd-edit-description').value.trim();
  const text = $('#pd-edit-text').value;
  const negative = $('#pd-edit-negative').value;
  setDrawerEditorBusy(true);
  setDrawerEditStatus('正在保存…');
  try {
    const payload = { title, category, description, text, negative,
                      generation_preset: $('#pd-edit-generation-preset').value };
    if (currentUser?.role === 'admin') {
      const raw = $('#pd-edit-nsfw').value;
      payload.nsfw = raw === '1' ? true : raw === '0' ? false : null;
    }
    await savePromptDetails(p, payload);
    if (creating) {
      let exampleError = '';
      if (promptDrawerNewExample) {
        try { await savePromptExample(p, promptDrawerNewExample); }
        catch (error) { exampleError = '提示词已新增，示例图上传失败：' + error.message; }
      }
      promptDrawerCreating = false;
      promptDrawerNewExample = null;
      if (promptDrawerFromCatalog) {
        state.promptTab = 'cat:' + p.category;
        $('#prompt-search').value = '';
        renderPromptTabs();
        renderPrompts('');
      } else {
        promptDrawerCatalogReady = true;
        promptDrawerCategory = p.category;
        $('#prompt-drawer-search').value = '';
        renderPromptDrawerCategories();
        renderPromptDrawerCards();
      }
      const grid = promptDrawerFromCatalog ? '#prompt-grid' : '#prompt-drawer-grid';
      const card = $$(grid + ' .pd-template').find(item => item.dataset.promptName === p.name);
      showPromptDrawerDetail(p, card || $(promptDrawerFromCatalog ? '#prompt-new' : '#prompt-drawer-search'));
      setPromptDrawerText(p, text, negative);
      setDrawerEditStatus(exampleError || '已新增提示词', exampleError ? 'warn' : 'ok');
    } else {
      updatePromptDrawerHeader(p);
      $('#prompt-drawer-image').alt = p.title + '示例图';
      setPromptDrawerText(p, text, negative);
      refreshDrawerCard(p);
      finishDrawerEdit('已保存');
    }
    loadPrompts();
  } catch (error) {
    setDrawerEditStatus('保存失败：' + error.message, 'warn');
  } finally {
    setDrawerEditorBusy(false);
  }
});
$('#pd-edit-example-pick').addEventListener('click', () => $('#pd-edit-file').click());
$('#pd-edit-file').addEventListener('change', async e => {
  const file = e.target.files[0];
  if (!file || promptDrawerEditingBusy) return;
  e.target.value = '';
  if (promptDrawerCreating) {
    promptDrawerNewExample = file;
    setDrawerEditStatus('已选择示例图：' + file.name);
    return;
  }
  const p = promptDrawerSelection?.prompt;
  if (!p?.name) return;
  setDrawerEditorBusy(true);
  setDrawerEditStatus('正在保存示例图…');
  try {
    await savePromptExample(p, file);
    setDrawerExample(p, '#pd-edit-image', '#pd-edit-picture');
    setDrawerExample(p, '#prompt-drawer-image', '#prompt-drawer-figure');
    $('#pd-edit-example-pick').textContent = '更换并保存示例图';
    $('#pd-edit-example-remove').hidden = !promptDrawerFromCatalog;
    refreshDrawerCard(p);
    loadPrompts();
    setDrawerEditStatus('示例图已保存', 'ok');
  } catch (error) {
    setDrawerEditStatus('示例图保存失败：' + error.message, 'warn');
  } finally {
    setDrawerEditorBusy(false);
    $('#pd-edit-example-pick').focus({ preventScroll: true });
  }
});

$('#pd-edit-delete').addEventListener('click', async () => {
  const p = promptDrawerSelection?.prompt;
  if (!promptDrawerFromCatalog || !p?.name || promptDrawerEditingBusy) return;
  if (!confirm('删除提示词「' + p.title + '」？示例图也会一起删除。')) return;
  setDrawerEditorBusy(true);
  try {
    await api('api/prompts/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: p.name }) });
    forgetPromptShortcuts(p.name);
    state.prompts = state.prompts.filter(item => item.name !== p.name);
    state.promptCategories = [...new Set(state.prompts.map(item => item.category))].sort();
    await loadPrompts();
    promptDrawer.close();
    toast('已删除：' + p.title);
  } catch (error) {
    setDrawerEditStatus('删除失败：' + error.message, 'warn');
  } finally {
    setDrawerEditorBusy(false);
  }
});

$('#pd-edit-example-remove').addEventListener('click', async () => {
  const p = promptDrawerSelection?.prompt;
  if (!promptDrawerFromCatalog || !p?.example || promptDrawerEditingBusy) return;
  if (!confirm('移除这张示例图？')) return;
  setDrawerEditorBusy(true);
  try {
    await api('api/prompts/example/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: p.name }) });
    p.example = '';
    setDrawerExample(p, '#pd-edit-image', '#pd-edit-picture');
    setDrawerExample(p, '#prompt-drawer-image', '#prompt-drawer-figure');
    $('#pd-edit-example-remove').hidden = true;
    $('#pd-edit-example-pick').textContent = '上传并保存示例图';
    loadPrompts();
    setDrawerEditStatus('示例图已移除', 'ok');
  } catch (error) {
    setDrawerEditStatus('示例图移除失败：' + error.message, 'warn');
  } finally {
    setDrawerEditorBusy(false);
    $('#pd-edit-example-pick').focus({ preventScroll: true });
  }
});

function dismissPromptDrawer() {
  if (promptDrawerEditingBusy) return;
  if (promptDrawerEditor.hidden) promptDrawer.close();
  else finishDrawerEdit();
}

$('#prompt-lib-btn').addEventListener('click', openPromptDrawer);
$('#fs-prompt-lib-btn').addEventListener('click', openPromptDrawer);
$('#prompt-drawer-close').addEventListener('click', dismissPromptDrawer);
$('#prompt-drawer-back').addEventListener('click', () => {
  if (promptDrawerFromCatalog) promptDrawer.close();
  else showPromptDrawerList();
});
$('#prompt-drawer-retry').addEventListener('click', loadPromptDrawerCatalog);
$('#prompt-drawer-search').addEventListener('input', () => {
  $('#prompt-drawer-scroll').scrollTop = 0;
  renderPromptDrawerCards();
});
$$('[data-pd-reveal]').forEach(button => button.addEventListener('click', () => {
  const image = button.parentElement.querySelector('img');
  image.classList.add('revealed');
  image.focus({ preventScroll: true });
}));
promptDrawer.addEventListener('click', e => {
  if (e.target !== promptDrawer || !promptDrawerEditor.hidden) return;
  const rect = promptDrawer.getBoundingClientRect();
  if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) {
    dismissPromptDrawer();
  }
});
promptDrawer.addEventListener('cancel', e => {
  if (promptDrawerEditingBusy || !promptDrawerEditor.hidden) {
    e.preventDefault();
    dismissPromptDrawer();
  }
});
promptDrawer.addEventListener('close', () => {
  if (!promptDrawer.open) {
    promptDrawerRequest?.abort();
    const name = promptDrawerSelection?.prompt.name;
    promptDrawerSelection = null;
    if (promptDrawerFromCatalog && state.view === 'prompts' && !document.activeElement.closest('#view-prompts')) {
      const card = $$('#prompt-grid .pd-template').find(item => item.dataset.promptName === name);
      (card || $('#prompt-new')).focus({ preventScroll: true });
    }
  }
});
$('#prompt-drawer-apply').addEventListener('click', async () => {
  if (!promptDrawerSelection || promptDrawerEditingBusy) return;
  const { prompt, text, negative } = promptDrawerSelection;
  if (promptDrawerFromCatalog) {
    promptDrawer.close();
    await applyLoadedPrompt(prompt, text, 'compose', negative);
    return;
  }
  const mode = promptDrawerMode;
  setDrawerEditorBusy(true);
  try {
    const preset = await applyPromptGenerationPreset(prompt, mode);
    applyPromptTemplate(mode, prompt, text, negative);
    promptDrawer.close();
    revealGenerateButton();
    toast('已应用：' + prompt.title + preset);
  } finally {
    setDrawerEditorBusy(false);
  }
});

/* ---------- 生成 ---------- */
function revealGenerateButton() {
  const button = $('#generate');
  const rect = button.getBoundingClientRect();
  const header = $('#studio-hud');
  const headerBottom = header ? header.getBoundingClientRect().bottom : 0;
  if (rect.top < headerBottom || rect.bottom > window.innerHeight) {
    button.scrollIntoView({ block: 'end' });
  }
}

function updateGenerationCreditQuote() {
  const quote = $('#gen-credit-quote');
  if (state.mode === 'i2v') {
    const duration = $('#i2v-duration');
    quote.textContent = duration.validity.valid ? `${Math.round(duration.valueAsNumber * generationCreditRates.videoSecond)} 积分` : '';
    return;
  }
  const count = Math.max(1, Math.min(4, Math.round(Number($('#count').value) || 1)));
  if (!$('#nowpay-controls').hidden && $('#nowpay-use').checked) {
    quote.textContent = `${count} 次`;
    return;
  }
  const isAccelerated = $('#adv-model').value === 'chatr' && $('#adv-lora').value === advPresets.turbo.file;
  const steps = Math.trunc(Number($('#adv-steps').value || 20));
  const rate = isAccelerated && steps <= 3 ? generationCreditRates.turbo
    : isAccelerated && steps === 4 ? generationCreditRates.fast : generationCreditRates.enhanced;
  quote.textContent = `${rate * count} 积分`;
}

function updateHint() {
  updateGenerationCreditQuote();
  const el = $('#gen-hint');
  if (!el) return;
  if (state.mode === 'i2v') {
    if (state.i2vEndImage && !state.i2vImage) el.textContent = '使用尾帧前请先上传首帧图';
    else if (!$('#prompt').value.trim()) el.textContent = '请输入视频提示词';
    else if (!state.i2vImage) el.textContent = '将使用提示词直接生成视频';
    else el.textContent = state.i2vEndImage ? '将从首帧过渡到尾帧' : '条件已满足';
  }
  else if (state.mode === 'edit') {
    el.textContent = state.source && (state.editOutfit1 || $('#prompt').value.trim())
      ? '条件已满足' : '需要原图，以及换衣描述或服装参考图';
  }
  else if (state.mode === 'faceswap') el.textContent = state.fsIdentity && state.target ? '条件已满足（固定提示词）' : '需要「人物照片」和「目标照片」两张图';
  else if (state.mode === 'smart_pose') {
    if (state.identity && state.pose) {
      syncSmartPosePrompt();
      el.textContent = $('#prompt').value.trim() ? '条件已满足' : '请填写提示词';
    } else {
      el.textContent = '需要人物照片和姿势参考图';
    }
  }
  else {
    el.textContent = $('#prompt').value.trim() ? '条件已满足' : '请填写提示词';
  }
  el.className = 'hint' + (el.textContent === '条件已满足' ? ' ok' : '');
}
$('#prompt').addEventListener('input', () => {
  if (state.mode !== 'faceswap') savePromptInput(state.mode);
  if (state.mode === 'compose') renderComposeOptions();
  updateHint();
});
$('#fs-prompt').addEventListener('input', () => savePromptInput('faceswap'));
$('#compose-negative').addEventListener('input', e => saveComposeNegative(e.target.value));
$('#ratio').addEventListener('change', () => { try { localStorage.setItem('studio.draft.ratio', $('#ratio').value); } catch (e) { /* 忽略 */ } });
$('#i2v-size').addEventListener('change', () => { try { localStorage.setItem('studio.draft.videoSize', $('#i2v-size').value); } catch (e) { /* 忽略 */ } });
$('#count').addEventListener('input', updateGenerationCreditQuote);
$('#count').addEventListener('change', () => {
  const v = Math.max(1, Math.min(4, Math.round(Number($('#count').value) || 1)));
  $('#count').value = v;
  try { localStorage.setItem('studio.draft.count', String(v)); } catch (e) { /* 忽略 */ }
  updateGenerationCreditQuote();
});

let generationSubmitState = '';
let generationSubmitTimer = null;
let generationSubmitMode = null;
let generationSubmitMessage = '';
let movingJob = null;
let queueRefresh = null;
let previewedJob = null;
let previewedEntry = null;
let queueTaskSuspended = false;
const queueModeLabels = { edit: '智能换衣', faceswap: '智能换脸', compose: '自由组合', smart_pose: '智能姿势', i2v: '图生视频' };

function workbenchQueue(mode = state.mode) {
  return state.jobQueue.filter(id => state.workbenchJobs.get(id)?.mode === mode);
}

function workbenchRunning() {
  return workbenchQueue().filter(id => state.workbenchJobs.get(id).job.status === 'running');
}

function workbenchWaiting() {
  return workbenchQueue().filter(id => state.workbenchJobs.get(id).job.status === 'queued');
}

function setWorkbenchStatus(mode, text, warning = false) {
  state.resultStatusByMode.set(mode, { text, warning });
  if (mode === state.mode) renderWorkbenchStatus();
}

function renderWorkbenchStatus(override) {
  const status = override || state.resultStatusByMode.get(state.mode);
  const el = $('#job-status');
  el.textContent = status?.text || '';
  el.className = status?.warning ? 'hint warn' : 'hint';
}

function updateGenerateButton() {
  const button = $('#generate');
  const phase = generationSubmitMode === state.mode ? generationSubmitState : '';
  const pending = generationSubmitState === 'pending';
  const longRunning = state.mode === 'i2v' && state.longRunning;
  const generating = workbenchQueue().length > 0;
  button.disabled = pending || longRunning;
  button.dataset.submitState = phase;
  $('#gen-start-icon').hidden = phase === 'pending' || generating || longRunning;
  $('#gen-submit-spinner').hidden = phase !== 'pending';
  $('#gen-button-label').textContent = longRunning ? '自动长视频生成中…' :
    phase === 'pending' ? '提交中…' : generating ? '＋ 继续排队生成' : '开始生成';
  const status = $('#gen-submit-status');
  status.textContent = '';
  status.className = phase === 'error' ? 'hint warn' : 'hint';
}

function setGenerationSubmitFeedback(phase, message = '', mode = state.mode) {
  clearTimeout(generationSubmitTimer);
  generationSubmitState = phase;
  generationSubmitMode = mode;
  generationSubmitMessage = message;
  updateGenerateButton();
  if (phase === 'sent') generationSubmitTimer = setTimeout(() => setGenerationSubmitFeedback(''), 4500);
}

function updateGeneratingUI() {
  updateGenerateButton();
  renderJobQueue();
}
function workbenchCancelTarget() {
  return workbenchRunning()[0];
}
function jobCancelPending(id) {
  return Boolean(id && (state.cancelingJob === id || state.workbenchJobs.get(id)?.job.cancel_requested));
}
function queueButton(label, style, onClick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'mini ' + style;
  button.textContent = label;
  button.onclick = onClick;
  return button;
}

function queueEntries() {
  const entries = state.jobQueue.filter(id => id !== state.longJobId).map(id => state.workbenchJobs.get(id)).filter(Boolean);
  if (state.longRunning && (!state.longQueueJob || isActiveJob(state.longQueueJob))) entries.push({
    mode: 'i2v', longVideo: true,
    job: state.longQueueJob || { id: 'long-video-session', status: 'running' },
  });
  return entries;
}

function queueTaskImages(job) {
  const meta = job.meta || {};
  const input = [
    ['source', meta.source_label || '原始素材'], ['identity', meta.identity_label || (meta.reference_layout === 'generic' ? '图1' : '头像')],
    ['pose', meta.pose_label || (meta.reference_layout === 'generic' ? '图2' : '姿势')], ['target', meta.target_label || '目标图'], ['end_image', meta.end_label || '尾帧'],
    ['outfit_ref', meta.outfit_label || meta.image3_label || (meta.reference_layout === 'generic' ? '图3' : '服装参考图')],
    ['edit_outfit_1', meta.outfit_label || '服装图1'], ['edit_outfit_2', '服装图2'],
  ].filter(([role]) => job.meta?.[role]).map(([role, label]) => ({
    url: 'api/jobs/' + encodeURIComponent(job.id) + '/input_thumb/' + role,
    fullUrl: 'api/jobs/' + encodeURIComponent(job.id) + '/input_file/' + role,
    label,
  }));
  return { output: [], input };
}

function queueThumbnail(url, alt) {
  const image = document.createElement('img');
  image.className = 'nsfw-media';
  image.alt = alt;
  image.loading = 'lazy';
  image.addEventListener('error', () => { image.hidden = true; }, { once: true });
  image.src = url;
  return image;
}

function renderQueueTaskMedia(job) {
  const container = $('#queue-task-media');
  const { output, input } = queueTaskImages(job);
  const signature = JSON.stringify([output, input]);
  if (container.dataset.images === signature) return;
  container.dataset.images = signature;
  container.replaceChildren();
  container.hidden = !output.length && !input.length;
  for (const [title, images] of [['已生成图片', output], ['原始素材', input]]) {
    if (!images.length) continue;
    const heading = document.createElement('h4');
    heading.textContent = title;
    const grid = document.createElement('div');
    grid.className = 'queue-task-images';
    for (const { url, fullUrl, label } of images) {
      const figure = document.createElement('figure');
      const caption = document.createElement('figcaption');
      caption.textContent = label;
      const image = queueThumbnail(url, '');
      image.style.cursor = 'zoom-in';
      image.onclick = () => {
        const entry = previewedEntry;
        queueTaskSuspended = Boolean(entry);
        $('#queue-task-preview').close();
        openLightbox(fullUrl || url, label);
      };
      figure.append(image, caption);
      grid.appendChild(figure);
    }
    container.append(heading, grid);
  }
}

function queueTaskModelFields(job, mode) {
  const { meta = {}, params = {} } = job;
  const video = mode === 'i2v';
  if (video) {
    const model = params.video_model ?? meta.video_model;
    const lora = model === 'minimax' ? minimaxVideoLora(params.steps ?? meta.steps) : model === '14b' ? '无（官方加速已合并）' : model === 'turbowan' ? '无 LoRA' : '';
    return ['视频模型', videoModelName(model), lora];
  }
  const lora = params.lora ?? meta.lora;
  const loraName = lora == null ? '' : (lora && lora !== 'none' ? loraDisplayName(lora) : '无 LoRA');
  return ['底模', modelDisplayName(params.model ?? meta.model, meta.model_key ?? params.model_key), loraName];
}

function renderQueueOverviewFields(job, mode) {
  const [modelLabel, model, lora] = queueTaskModelFields(job, mode);
  const fields = document.createElement('span');
  fields.className = 'queue-item-meta';
  for (const [label, value] of [
    [modelLabel, model || '—'], ['LoRA 模型', lora || '—'],
    ['提示词模板', job.meta?.prompt_template || (job.meta ? '未使用模板' : '—')],
  ]) {
    const field = document.createElement('span');
    field.className = 'queue-meta-field';
    field.title = label + ' ' + value;
    const name = document.createElement('span');
    name.className = 'queue-meta-label';
    name.textContent = label;
    const content = document.createElement('b');
    content.textContent = value;
    field.append(name, content);
    fields.appendChild(field);
  }
  return fields;
}

function renderQueueRow(entry, waiting, index, showMetadata) {
  const { job, mode, longVideo } = entry;
  const { id } = job;
  const queued = job.status === 'queued';
  const row = document.createElement('div');
  row.className = 'qrow' + (queued ? '' : ' is-running');
  row.dataset.jobId = id;
  const preview = queueButton('', 'queue-item-preview', () => openQueueTask(entry));
  preview.title = '查看生成参数';
  preview.setAttribute('aria-haspopup', 'dialog');
  row.onclick = event => {
    if (!event.target.closest('button, .queue-actions')) openQueueTask(entry);
  };
  const modeLabel = document.createElement('span');
  modeLabel.className = 'queue-item-mode';
  modeLabel.textContent = longVideo ? '自动长视频' : queueModeLabels[mode];
  const label = document.createElement('span');
  label.className = 'queue-item-id';
  label.textContent = id === 'long-video-session' ? '' : (queued ? `${index + 1}. ${id}` : id);
  label.title = label.textContent;
  const text = document.createElement('span');
  text.className = 'queue-item-text';
  text.append(modeLabel, label);
  if (showMetadata) text.appendChild(renderQueueOverviewFields(job, mode));
  const cover = document.createElement('span');
  cover.className = 'queue-cover';
  cover.setAttribute('aria-hidden', 'true');
  const { output, input } = queueTaskImages(job);
  const images = [...output, ...input];
  if (images.length) {
    const image = queueThumbnail(images[0].url, '');
    image.setAttribute('data-material-zoom', '');
    cover.appendChild(image);
    if (images.length > 1) {
      const count = document.createElement('span');
      count.className = 'queue-cover-count';
      count.textContent = '+' + (images.length - 1);
      cover.appendChild(count);
      preview.title = '查看全部 ' + images.length + ' 张图片和生成参数';
    }
  }
  preview.append(cover, text);
  const actions = document.createElement('div');
  actions.className = 'queue-actions';
  const canceling = jobCancelPending(id) || (longVideo && state.longCancel);
  if (queued) {
    const peers = waiting.filter(peer => peer.job.platform === job.platform && peer.job.instance === job.instance);
    const position = peers.indexOf(entry);
    for (const [direction, glyph, title, atEdge] of [
      ['up', '↑', '上移', position === 0], ['down', '↓', '下移', position === peers.length - 1],
    ]) {
      const move = queueButton(glyph, 'queue-move', () => moveQueuedJob(id, direction));
      move.dataset.queueMove = direction;
      move.title = title;
      move.setAttribute('aria-label', title + ' ' + id);
      move.disabled = atEdge || Boolean(movingJob || state.cancelingJob);
      actions.appendChild(move);
    }
  }
  const cancelLabel = longVideo ? '取消长视频' : queued ? '移除' : '取消当前任务';
  const cancel = queueButton(canceling ? (queued && !longVideo ? '正在移除…' : '正在取消…') : cancelLabel,
    'danger', () => longVideo ? cancelLongVideo() : cancelJob(id, queued));
  cancel.disabled = canceling || Boolean(state.cancelingJob || movingJob);
  actions.appendChild(cancel);
  row.append(preview, actions);
  return row;
}

function renderQueueList(target, running, waiting, limit, showMetadata = false) {
  const visibleRunning = running.slice(0, limit);
  const visibleWaiting = waiting.slice(0, limit - visibleRunning.length);
  target.replaceChildren();
  for (const [title, entries] of [
    ['正在生成', visibleRunning],
    [waiting.length ? `等待队列（${waiting.length}）` : '等待队列', visibleWaiting],
  ]) {
    if (!entries.length) continue;
    const heading = document.createElement('div');
    heading.className = 'queue-heading';
    heading.textContent = title;
    target.append(heading, ...entries.map((entry, i) => renderQueueRow(entry, waiting, i, showMetadata)));
  }
}

function renderJobQueue() {
  const entries = queueEntries();
  const running = entries.filter(entry => entry.job.status === 'running');
  const waiting = entries.filter(entry => entry.job.status === 'queued')
    .sort((a, b) => (a.job.queue_order ?? Infinity) - (b.job.queue_order ?? Infinity));
  $('#job-queue').hidden = !entries.length;
  renderQueueList($('#compact-job-queue'), running, waiting, 5);
  const fullLists = [$('#full-job-queue')];
  if ($('#queue-preview').open) fullLists.push($('#preview-job-queue'));
  for (const list of fullLists) {
    renderQueueList(list, running, waiting, entries.length, true);
    if (!entries.length) {
      const empty = document.createElement('div');
      empty.className = 'hint';
      empty.textContent = '暂无正在生成或等待的任务';
      list.appendChild(empty);
    }
  }
}

function queueTaskCopyButton(target, label) {
  return `<button type="button" class="queue-task-copy" data-task-copy="${target}" title="复制${label}" aria-label="复制${label}"><svg class="studio-icon" aria-hidden="true"><use href="#studio-copy"></use></svg></button>`;
}
function queueTaskFields(fields) {
  return fields.filter(([, value]) => value != null && value !== '').map(([label, value, copyId]) => {
    const content = copyId
      ? `<span id="${copyId}">${esc(value)}</span> ${queueTaskCopyButton(copyId, label)}`
      : esc(value);
    return `<div class="mrow"><span>${esc(label)}</span><b>${content}</b></div>`;
  }).join('');
}

function renderQueueTaskOutput(job, entry = {}) {
  const section = $('#queue-task-output');
  const box = $('#queue-task-output-media');
  if (!entry.fromHistory) { section.hidden = true; box.replaceChildren(); return; }
  const items = (job.items || []).filter(isCompletedResultItem);
  const target = (entry.focusFile && items.find(item => item.file === entry.focusFile)) || items[0];
  if (!target) { section.hidden = true; box.replaceChildren(); return; }
  section.hidden = false;
  box.replaceChildren();
  const video = isVideoFile(target.file);
  const image = new Image();
  image.className = 'nsfw-media';
  image.alt = '生成结果';
  image.src = video ? outputThumbUrl(target.file) : 'out/' + target.file;
  image.onclick = () => {
    const current = previewedEntry;
    queueTaskSuspended = Boolean(current);
    const nav = entry.navList && entry.navIndex != null
      ? { list: entry.navList, index: entry.navIndex } : null;
    $('#queue-task-preview').close();
    openLightbox('out/' + target.file, '生成结果', { job, item: target }, false, nav);
  };
  box.appendChild(image);
}

function updateQueueTask(job, mode, entry = {}) {
  $('#queue-task-title').textContent = (queueModeLabels[mode] || '生成') + '任务';
  renderQueueTaskOutput(job, entry);
  renderQueueTaskMedia(job);
  const statuses = { queued: '等待中', running: '正在生成', done: '已完成', failed: '失败', canceled: '已取消' };
  const meta = job.meta || {};
  const params = job.params || {};
  const item = job.items?.[0] || {};
  const video = mode === 'i2v';
  const width = params.width ?? meta.width;
  const height = params.height ?? meta.height;
  const [modelLabel, model, loraLabel] = queueTaskModelFields(job, mode);
  const lora = params.lora ?? meta.lora;
  const strength = params.lora_strength ?? meta.lora_strength;
  const orientations = { auto: '自动', landscape: '横屏', portrait: '竖屏', square: '方形' };
  const status = $('#queue-task-status');
  status.textContent = job.cancel_requested ? '正在取消…' : (statuses[job.status] || '');
  status.dataset.status = job.status || '';
  status.hidden = !status.textContent;
  $('#queue-task-summary-fields').innerHTML = queueTaskFields([
    ['任务编号', job.id === 'long-video-session' ? '' : job.id, 'queue-task-id-value'],
    ['提交时间', job.created?.replace('T', ' ')],
    ['生成数量', job.total],
  ]);
  const modelFields = queueTaskFields([
    [modelLabel, model],
    ['LoRA 模型', loraLabel],
    ['LoRA 强度', !video && lora && lora !== 'none' ? strength : null],
  ]);
  const basicFields = queueTaskFields([
    ['提示词模板', meta.prompt_template],
    ['尺寸', width && height ? `${width} × ${height}` : null],
    ['图片比例', video ? null : (meta.ratio === 'original' ? '保持原图比例' : meta.ratio)],
    ['视频分辨率', video ? meta.video_size : null],
    ['画面方向', video ? orientations[meta.orientation] : null],
    ['视频时长', video && meta.duration ? `${meta.duration} 秒` : null],
  ]);
  const sampleFields = queueTaskFields([
    ['采样步数', params.steps ?? meta.steps],
    ['采样器', video ? null : params.sampler], ['调度器', video ? null : params.scheduler],
    ['CFG', video ? null : (params.cfg ?? meta.cfg)],
    ['种子', item.seed ?? meta.seed ?? (meta.seed_mode === 'random' ? '随机' : null)],
  ]);
  const promptBlocks = [
    ['正向提示词', item.prompt_user || meta.prompt, 'queue-task-positive-value'],
    ['负向提示词', item.negative, 'queue-task-negative-value'],
  ].filter(([, text]) => text).map(([label, text, id]) =>
    `<div><div class="queue-task-prompt-head"><span>${label}</span>${queueTaskCopyButton(id, label)}</div><pre id="${id}">${esc(text)}</pre></div>`).join('');
  const config = [
    ['模型配置', modelFields], ['基础设置', basicFields],
  ].filter(([, fields]) => fields).map(([label, fields]) => `<div><h5>${label}</h5>${fields}</div>`).join('');
  for (const [section, body, content] of [
    ['#queue-task-prompts', '#queue-task-prompt-blocks', promptBlocks],
    ['#queue-task-config', '#queue-task-config-fields', config],
    ['#queue-task-sampling', '#queue-task-sampling-fields', sampleFields],
  ]) {
    $(section).hidden = !content;
    $(body).innerHTML = content;
  }
  $('#queue-task-error').textContent = job.error || '';
  $('#queue-task-error').hidden = !job.error;
}
$('#queue-task-info').addEventListener('click', async event => {
  const button = event.target.closest('[data-task-copy]');
  if (!button) return;
  const text = document.getElementById(button.dataset.taskCopy)?.textContent;
  if (text) toast(await copyText(text) ? '已复制' : '复制失败，请手动选择');
});

async function openQueueTask(entry) {
  const dialog = $('#queue-task-preview');
  const id = entry.job.id;
  previewedJob = id;
  previewedEntry = entry;
  updateQueueTask(entry.job, entry.mode, entry);
  $('#queue-task-info').scrollTop = 0;
  if (!dialog.open) dialog.showModal();
  if (id === 'long-video-session') return;
  try {
    const job = await api('api/jobs/' + encodeURIComponent(id));
    if (dialog.open && previewedJob === id) updateQueueTask(job, entry.mode, entry);
  } catch (error) {
    if (dialog.open && previewedJob === id) toast('读取任务失败：' + error.message);
  }
}
async function regenerateFromJob(entry) {
  const job = entry.job || {};
  const meta = job.meta || {};
  const params = job.params || {};
  const item = (job.items || [])[0] || {};
  const rawMode = entry.mode || job.mode || 'compose';
  const mode = ['edit', 'faceswap', 'compose', 'smart_pose', 'i2v'].includes(rawMode) ? rawMode : 'compose';
  setMode(mode, false);
  const prompt = item.prompt_user || item.prompt || meta.prompt || '';
  const negative = item.negative || meta.negative || '';
  applyPromptTemplate(mode, null, prompt, negative);
  if (mode === 'i2v' && negative) $('#i2v-negative').value = negative;

  await loadLoras();
  const setOption = (selector, value) => {
    if (value == null) return;
    const select = $(selector);
    if (select && [...select.options].some(option => option.value === String(value))) select.value = String(value);
  };
  setOption('#adv-model', meta.model_key);
  setOption('#adv-lora', meta.lora || 'none');
  if (meta.lora_strength != null) $('#adv-strength').value = meta.lora_strength;
  if (meta.steps != null) $('#adv-steps').value = meta.steps;
  setOption('#ratio', meta.ratio);
  if (job.total) $('#count').value = Math.max(1, Math.min(4, Number(job.total) || 1));
  if (mode === 'i2v') {
    setOption('#i2v-model', meta.video_model);
    setOption('#i2v-size', meta.video_size);
    setOption('#i2v-orientation', meta.orientation);
    if (meta.duration) $('#i2v-duration').value = meta.duration;
    if (meta.steps != null) $('#i2v-steps').value = meta.steps;
  }

  const loadInput = async (role, kind) => {
    if (!meta[role]) return;
    try {
      const file = await fetchMaterialFile('api/jobs/' + encodeURIComponent(job.id) + '/input_file/' + role, meta[role]);
      setUpload(kind, file);
    } catch (error) {
      console.warn('跳过无法恢复的素材', role, error);
    }
  };
  if (mode === 'edit') {
    await loadInput('source', 'source');
    await loadInput('edit_outfit_1', 'editOutfit1');
  } else if (mode === 'faceswap') {
    await loadInput('identity', 'fsIdentity');
    await loadInput('target', 'target');
  } else if (mode === 'smart_pose') {
    await loadInput('identity', 'identity');
    await loadInput('pose', 'pose');
    await loadInput('outfit_ref', 'smartOutfitImage');
  } else if (mode === 'i2v') {
    await loadInput('source', 'i2vImage');
    await loadInput('end_image', 'i2vEndImage');
  } else {
    await loadInput('identity', 'identity');
    await loadInput('pose', 'pose');
    await loadInput('outfit_ref', 'composeImage3');
  }
  renderPicks();
  renderPreviews();
  updateHint();
}

$('#queue-task-regenerate').addEventListener('click', async event => {
  const entry = previewedEntry;
  if (!entry) return;
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = '准备中…';
  try {
    await regenerateFromJob(entry);
    $('#queue-task-preview').close();
    showView('workbench');
    toast('已把任务配置转到工作台');
  } catch (error) {
    toast('重新生成失败：' + error.message);
  } finally {
    button.disabled = false;
    button.textContent = '重新生成';
  }
});
$('#queue-task-close').addEventListener('click', () => $('#queue-task-preview').close());
for (const id of ['#queue-preview', '#queue-task-preview']) {
  $(id).addEventListener('click', event => {
    const dialog = event.currentTarget;
    if (event.target !== dialog) return;
    const { left, right, top, bottom } = dialog.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) dialog.close();
  });
}
$('#queue-task-preview').addEventListener('close', event => {
  if (!event.currentTarget.open && !queueTaskSuspended) {
    previewedJob = null;
    previewedEntry = null;
  }
});

function cancelLongVideo() {
  state.longCancel = true;
  if (state.longJobId) cancelJob(state.longJobId);
  else refreshWorkbenchActivity();
}
async function moveQueuedJob(id, direction) {
  if (movingJob || state.cancelingJob) return;
  movingJob = id;
  renderJobQueue();
  try {
    const response = await api('api/jobs/' + id + '/move', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ direction }) });
    for (const position of response.jobs || []) {
      const entry = state.workbenchJobs.get(position.id);
      if (entry && position.queue_revision >= (entry.job.queue_revision ?? 0)) Object.assign(entry.job, position);
      if (state.longQueueJob?.id === position.id &&
          position.queue_revision >= (state.longQueueJob.queue_revision ?? 0)) Object.assign(state.longQueueJob, position);
    }
  } catch (error) {
    toast('调整失败：' + error.message);
  } finally {
    movingJob = null;
    refreshWorkbenchActivity();
  }
}
async function cancelJob(id, queuedOnly = false) {
  if (state.cancelingJob) return;
  state.cancelingJob = id;
  refreshWorkbenchActivity();
  try {
    await api('api/jobs/' + id + '/cancel' + (queuedOnly ? '?queued_only=1' : ''), { method: 'POST' });
    toast(queuedOnly ? '已移出等待队列' : '已请求取消当前任务');
  } catch (e) {
    toast('取消失败：' + e.message);
    state.cancelingJob = null;
    refreshWorkbenchActivity();
  }
}
function draftRef(slot, rec) {
  const isPose = rec.library ? rec.library === 'pose' : slot === 'pose';
  const thumbBase = isPose ? 'api/ref_pose_thumb/' : 'api/ref_portrait_thumb/';
  const imgBase = isPose ? 'api/ref_pose_img/' : 'api/ref_portrait_img/';
  return {
    type: 'ref', name: rec.name, label: rec.label || rec.name,
    category: rec.category || '', hair: rec.hair || '', hairstyle: rec.hairstyle || '',
    view: rec.view || '',
    library: isPose ? 'pose' : 'avatar',
    people: rec.people || '',
    pose_prompt: rec.pose_prompt || '',
    scene_prompt: rec.scene_prompt || '',
    outfit_prompt: rec.outfit_prompt || '',
    url: thumbBase + encodeURIComponent(rec.name),
    fullUrl: imgBase + encodeURIComponent(rec.name),
  };
}
async function restoreDraftFiles() {
  let refs = {};
  try {
    refs = JSON.parse(localStorage.getItem('studio.draft.refs') || '{}') || {};
  } catch (e) { /* 忽略 */ }
  const slots = [
    ...['source', 'target', 'fsIdentity', 'i2vImage', 'i2vEndImage', 'smartOutfitImage', 'composeImage3', 'editOutfit1']
      .map(slot => [state, slot, slot, refs[slot]]),
    ...Object.entries(state.referenceDrafts).flatMap(([mode, draft]) =>
      ['identity', 'pose'].map(slot => [draft, slot, materialDraftKey(slot, mode),
        (mode === 'compose' ? refs : refs.smartPose)?.[slot]])),
  ];
  for (const [owner, slot, key, ref] of slots) {
    if (owner[slot]) continue;
    if (ref?.name) { owner[slot] = draftRef(slot, ref); continue; }
    const rec = await idbGet(key);
    if (!rec || !rec.blob) continue;
    try {
      const name = rec.name || (slot + '.png');
      const file = new File([rec.blob], name, { type: rec.type || rec.blob.type || 'image/png' });
      const url = URL.createObjectURL(file);
      if (!owner[slot]) owner[slot] = { type: 'file', file, url, fullUrl: url, label: name, mask: slot === 'target' ? rec.mask : null,
        libraryRef: rec.libraryRef || null };
    } catch (e) { /* 忽略 */ }
  }
  renderPicks();
  renderPreviews();
  updateHint();
}
function workbenchModeOf(job) {
  for (const name of [job?.mode, job?.route]) {
    if (['edit', 'faceswap', 'compose', 'smart_pose', 'i2v'].includes(name)) return name;
    if (['compose_both', 'compose_identity', 'compose_pose', 'compose_none', 'compose_reference', 't2i'].includes(name)) return 'compose';
    if (['merge', 'interp'].includes(name)) return 'i2v';
  }
  return null;
}

function resultStorageKey(mode) {
  return 'studio.result.mode.' + mode;
}

function restoreResult(mode, entries) {
  if (state.resultsByMode.has(mode)) return;
  let file = null;
  try {
    file = localStorage.getItem(resultStorageKey(mode)) ||
      localStorage.getItem(mode === 'i2v' ? 'studio.result.video' : 'studio.result.image');
  } catch (e) { /* 忽略 */ }
  const completed = entries.filter(({ job }) => !isActiveJob(job));
  const result = completed.find(entry => entry.item.file === file) || completed[0];
  if (!result) return;
  renderResultFile(result.item.file, result.job, mode);
  if (!workbenchQueue(mode).length && !state.resultStatusByMode.has(mode)) {
    setWorkbenchStatus(mode, '已恢复生成结果');
  }
}

function isActiveJob(job) {
  return job.status === 'queued' || job.status === 'running';
}

function restoreWorkbenchJobs() {
  if (queueRefresh) return queueRefresh;
  queueRefresh = api('api/jobs?active=1').then(list => {
    const restored = list.filter(job => isActiveJob(job) && workbenchModeOf(job) &&
      job.id !== state.longJobId && !state.workbenchJobs.has(job.id)).reverse();
    if (!restored.length) return;
    for (const job of restored) {
      state.workbenchJobs.set(job.id, { mode: workbenchModeOf(job), job });
    }
    state.jobQueue = [...restored.map(job => job.id), ...state.jobQueue];
    refreshWorkbenchActivity();
    restored.forEach(job => pollJob(job.id));
  }).catch(() => {}).finally(() => { queueRefresh = null; });
  return queueRefresh;
}
setInterval(() => {
  if (!document.hidden && (state.view === 'workbench' || state.view === 'queue')) restoreWorkbenchJobs();
}, 8000);

function composeIdentityLabel(sel) {
  if (!sel || sel.type !== 'ref') return '';
  return [sel.label, sel.category, sel.hair, sel.hairstyle]
    .filter((v, i, a) => v && a.indexOf(v) === i).join(' · ');
}
function composePoseLabel(sel) {
  if (!sel || sel.type !== 'ref') return '';
  return [sel.label, sel.view, sel.category]
    .filter((v, i, a) => v && a.indexOf(v) === i).join(' · ');
}
function smartPosePromptSections(outfitChoices = currentSmartOutfit()) {
  const { identity, pose: selected } = state.referenceDrafts.smart_pose;
  const avatar = composeIdentityLabel(identity);
  const pose = state.poses.find(ref => selected?.type === 'ref' && ref.name === selected.name) || selected;
  const action = pose?.pose_prompt || (selected?.type === 'ref' ? composePoseLabel({ ...selected, ...pose }) : '');
  const outfit = smartOutfitText(outfitChoices) || pose?.outfit_prompt;
  return {
    intro: '请根据两张参考图生成一张完整的真人照片。',
    avatar: '人物：以头像参考图（<image 2>）为准，保持脸型、五官、发型、发色和肤色一致。' + (avatar ? '参考信息：' + avatar + '。' : ''),
    pose: '姿势：按姿势参考图（<image 1>）复现动作和镜头角度。最终画面呈现真实人物。' + (action ? ' ' + action : ''),
    scene: pose?.scene_prompt ? '场景：' + pose.scene_prompt : '',
    outfit: outfit ? '服装：' + outfit : '',
    style: '风格：写实商业摄影，85mm 人像镜头，柔和自然光，保留真实肤质和织物细节。人物比例、手部和五官自然，画面无文字、标志或水印。',
  };
}

function syncSmartPosePrompt(changedSections = []) {
  const input = $('#prompt');
  const active = state.mode === 'smart_pose';
  const draft = state.promptDrafts.smart_pose;
  if (draft?.resetForPose) {
    resetSmartPosePrompt();
    return;
  }
  const previous = draft?.generated;
  const generated = smartPosePromptSections();
  let text = active ? input.value : (draft?.text || '');
  const headings = { pose: '姿势', scene: '场景', outfit: '服装' };
  if (!previous) {
    const extra = text.trim();
    text = [...Object.values(generated), extra && '补充描述：' + extra].filter(Boolean).join('\n');
  } else {
    if (!changedSections.length && Object.keys(generated).every(key => generated[key] === previous[key])) return;
    for (const key of ['avatar', 'pose', 'scene', 'outfit']) {
      if (!previous[key] || previous[key] === generated[key]) continue;
      // Match a complete section so edits to that section stay in the draft.
      text = ('\n' + text + '\n').replace('\n' + previous[key] + '\n',
        () => generated[key] ? '\n' + generated[key] + '\n' : '\n').slice(1, -1);
    }
    for (const [key, heading] of Object.entries(headings)) {
      const edited = new RegExp('(^|\\n)' + heading + '[：:][^\\n]*');
      if (changedSections.includes(key) && edited.test(text) &&
          (!generated[key] || !('\n' + text + '\n').includes('\n' + generated[key] + '\n'))) {
        text = generated[key]
          ? text.replace(edited, (_, start) => start + generated[key])
          : text.replace(new RegExp(edited.source + '(?:\\n|$)'), (_, start) => start);
      }
      if ((previous[key] && !changedSections.includes(key)) || !generated[key] || edited.test(text)) continue;
      const nextSection = (key === 'pose' && generated.scene && text.includes('\n' + generated.scene) && generated.scene)
        || (key !== 'outfit' && generated.outfit && text.includes('\n' + generated.outfit) && generated.outfit)
        || generated.style;
      const anchor = '\n' + nextSection;
      text = text.includes(anchor)
        ? text.replace(anchor, () => '\n' + generated[key] + anchor)
        : [text, generated[key]].filter(Boolean).join('\n');
    }
  }
  if (active) input.value = text;
  savePromptDraft('smart_pose', { ...draft, text, generated });
}

function resetSmartPosePrompt() {
  const outfitChoices = state.smartOutfitImage ? currentSmartOutfit() : {};
  const generated = smartPosePromptSections(outfitChoices);
  const text = Object.values(generated).filter(Boolean).join('\n');
  if (state.mode === 'smart_pose') $('#prompt').value = text;
  savePromptDraft('smart_pose', { text, template: null, generated, outfitChoices });
}

$('#prompt-reset').addEventListener('click', async event => {
  const button = event.currentTarget;
  const mode = state.mode;
  const input = modePromptInput(mode);
  const before = input.value;
  if (mode === 'smart_pose') {
    const { identity, pose } = state.referenceDrafts.smart_pose;
    if (!identity || !pose) { toast('请先选择人物照片和姿势参考图'); return; }
    button.disabled = true;
    button.textContent = '重置中…';
    try {
      const updates = await Promise.all([
        identity.type === 'ref' ? readReferenceForReset(identity, 'api/ref_portraits', 'portraits') : null,
        pose.type === 'ref' && /\.png$/i.test(pose.name) ? readReferenceForReset(pose, 'api/ref_poses', 'poses') : null,
      ]);
      if (state.mode !== 'smart_pose' || state.identity !== identity || state.pose !== pose || input.value !== before) return;
      for (const [index, ref, catalog] of [[0, identity, state.portraits], [1, pose, state.poses]]) {
        if (!updates[index]) continue;
        Object.assign(ref, updates[index]);
        const item = catalog.find(row => row.name === ref.name);
        if (item) Object.assign(item, updates[index]);
      }
      saveDraftRefs();
      resetSmartPosePrompt();
      updateHint();
      toast('已同步素材库提示词');
    } catch (error) {
      toast('重置失败：' + error.message);
    } finally {
      button.disabled = false;
      button.textContent = '重置';
    }
    return;
  }
  if (mode === 'edit') {
    try {
      const r = await api('api/prompts/edit_preset.txt');
      applyPromptTemplate('edit', null, r.text || '');
      toast('已恢复默认提示词');
    } catch (error) { toast('重置失败：' + error.message); }
    return;
  }
  applyPromptTemplate(mode, null, '');
  toast('已清空提示词');
});
$('#prompt-copy').addEventListener('click', async () => {
  const text = $('#prompt').value;
  if (!text.trim()) { toast('提示词为空'); return; }
  toast(await copyText(text) ? '已复制提示词' : '复制失败');
});
$('#prompt-clear').addEventListener('click', () => {
  const mode = state.mode;
  modePromptInput(mode).value = '';
  savePromptDraft(mode, { text: '', template: null });
  if (mode === 'compose') renderComposeOptions();
  updateHint();
  toast('已清除提示词');
});
$('#fs-prompt-reset').addEventListener('click', async () => {
  try {
    const r = await api('api/prompts/faceswap_preset.txt');
    applyPromptTemplate('faceswap', null, r.text || '');
    toast('已恢复默认提示词');
  } catch (error) { toast('重置失败：' + error.message); }
});
$('#fs-prompt-copy').addEventListener('click', async () => {
  const text = $('#fs-prompt').value;
  if (!text.trim()) { toast('提示词为空'); return; }
  toast(await copyText(text) ? '已复制提示词' : '复制失败');
});
$('#fs-prompt-clear').addEventListener('click', () => {
  $('#fs-prompt').value = '';
  savePromptDraft('faceswap', { text: '', template: null });
  updateHint();
  toast('已清除提示词');
});

async function readReferenceForReset(ref, url, collection) {
  const response = await api(url, { cache: 'no-store' });
  const latest = response[collection]?.find(row => row.name === ref.name);
  if (!latest) throw new Error('参考素材已找不到，请重新选择');
  return latest;
}

function appendGenerationSeed(form, seed) {
  form.append('seed_mode', seed === '' ? 'random' : 'fixed');
  if (seed !== '') form.append('seed', seed);
}

async function generate() {
  if (generationSubmitState === 'pending') return;
  if (state.mode === 'i2v' && state.longRunning) { toast('自动长视频正在生成，请先取消', 'warn'); return; }
  const seedPrefix = state.mode === 'i2v' ? 'i2v' : 'adv';
  let seed = '';
  if ($('#' + seedPrefix + '-seed-mode').value === 'fixed') {
    const input = $('#' + seedPrefix + '-seed');
    if (!input.validity.valid) $('#adv-panel').open = true;
    if (!input.reportValidity()) return;
    seed = String(input.valueAsNumber);
  }
  let target = null;
  if (pendingModePreset && loraLoadRequest) {
    const mode = state.mode;
    setGenerationSubmitFeedback('pending', '正在加载默认参数');
    while (loraLoading && loraLoadRequest) await loraLoadRequest;
    setGenerationSubmitFeedback('');
    if (state.mode !== mode) return;
  }
  const mode = state.mode;
  if (mode !== 'i2v' && $('#adv-lora').selectedOptions[0]?.disabled) {
    toast('当前 LoRA 未安装，请选择其他生成模式或 LoRA', 'warn');
    return;
  }
  const fd = new FormData();
  fd.append('mode', mode);
  const useNowPay = !$('#nowpay-controls').hidden && mode !== 'i2v' && $('#nowpay-use').checked;
  if (useNowPay) {
    fd.append('payment', 'nowpay');
    fd.append('nowpay_request_id', crypto.randomUUID().replaceAll('-', ''));
  }
  appendGenerationSeed(fd, seed);
  if (mode === 'smart_pose' && state.identity && state.pose) syncSmartPosePrompt();
  const basePrompt = modePromptInput(mode).value.trim();
  fd.append('prompt', basePrompt);
  const tplLabel = promptTemplateLabel(mode, basePrompt);
  if (tplLabel) fd.append('prompt_template', tplLabel);
  fd.append('ratio', $('#ratio').value);
  fd.append('count', String(Math.max(1, Math.min(4, Math.round(Number($('#count').value) || 1)))));
  fd.append('platform', state.platform);
  if (state.mode === 'i2v') {
    fd.append('lora', 'none');
    fd.append('lora_strength', '1');
    fd.append('model', 'noct');
  } else {
    if (mode === 'smart_pose' && (!state.identity || !state.pose)) { toast('请选择人物照片和姿势参考图', 'warn'); return; }
    if (mode === 'smart_pose' && !basePrompt) { toast('请填写提示词', 'warn'); return; }
    if (mode === 'compose') {
      if (!basePrompt) { toast('请输入提示词', 'warn'); return; }
      fd.append('reference_layout', 'generic');
      if (state.identity?.library) fd.append('image1_library', state.identity.library);
      if (state.pose?.library) fd.append('image2_library', state.pose.library);
    }
    if ($('#adv-lora').value) fd.append('lora', $('#adv-lora').value);
    fd.append('lora_strength', $('#adv-strength').value || '1');
    fd.append('steps', $('#adv-steps').value || '20');
    fd.append('model', $('#adv-model').value || 'noct');
  }
  if (state.platform === 'vast') {
    const iid = localStorage.getItem('studio.instance') || '';
    if (!iid) { toast('请在设置里填写 Vast 实例 ID', 'warn'); return; }
    fd.append('instance_id', iid);
  }
  const putSel = (sel, refField, fileField) => {
    if (!sel) return;
    if (sel.type === 'ref') fd.append(refField, sel.name);
    if (sel.type === 'file') fd.append(fileField, sel.file);
  };
  const selTitle = sel => sel?.label || sel?.libraryRef?.label || '';
  if (state.mode === 'i2v') {
    if (state.platform !== 'autodl') { toast('视频生成暂只支持 AutoDL', 'warn'); return; }
    if (state.i2vEndImage && !state.i2vImage) { toast('使用尾帧前请先上传首帧图', 'warn'); return; }
    if (!$('#prompt').value.trim()) { toast('请输入视频提示词', 'warn'); return; }
    if (state.i2vImage) {
      if (state.i2vImage.outputRef) fd.append('source_output', state.i2vImage.outputRef);
      else fd.append('source_image', state.i2vImage.file);
      if (selTitle(state.i2vImage)) fd.append('source_label', selTitle(state.i2vImage));
    }
    if (state.i2vEndImage) {
      fd.append('end_image', state.i2vEndImage.file);
      if (selTitle(state.i2vEndImage)) fd.append('end_label', selTitle(state.i2vEndImage));
    }
    const videoModel = $('#i2v-model').value;
    fd.append('video_model', videoModel);
    fd.append('video_size', $('#i2v-size').value);
    fd.append('orientation', $('#i2v-orientation').value);
    const duration = $('#i2v-duration');
    if (!duration.reportValidity()) return;
    fd.append('duration', duration.value);
    fd.append('steps', $('#i2v-steps').value || '8');
    if (videoModel !== 'turbowan') fd.append('negative', $('#i2v-negative').value.trim());
  } else if (state.mode === 'edit') {
    if (!state.source) { toast('请上传人物照片', 'warn'); return; }
    fd.append('source_image', state.source.file);
    if (selTitle(state.source)) fd.append('source_label', selTitle(state.source));
    if (!basePrompt && !state.editOutfit1) { toast('请填写换衣描述或添加服装参考图', 'warn'); return; }
    if (state.editOutfit1?.file) fd.append('edit_outfit_1', state.editOutfit1.file);
    if (selTitle(state.editOutfit1)) fd.append('outfit_label', selTitle(state.editOutfit1));
  } else if (state.mode === 'faceswap') {
    if (!state.fsIdentity) { toast('请选择人物照片', 'warn'); return; }
    if (!state.target) { toast('请上传目标照片', 'warn'); return; }
    putSel(state.fsIdentity, 'identity_ref', 'identity_image');
    if (selTitle(state.fsIdentity)) fd.append('identity_label', selTitle(state.fsIdentity));
    if (selTitle(state.target)) fd.append('target_label', selTitle(state.target));
    target = state.target;
  } else {
    putSel(state.identity, 'identity_ref', 'identity_image');
    putSel(state.pose, 'pose_ref', 'pose_image');
    if (mode === 'smart_pose' && state.smartOutfitImage?.file) fd.append('outfit_image', state.smartOutfitImage.file);
    if (mode === 'compose' && state.composeImage3?.file) fd.append('image3', state.composeImage3.file);
    fd.append('negative', $('#compose-negative').value.trim());
    if (state.identity && state.identity.type === 'ref') fd.append('identity_label', composeIdentityLabel(state.identity));
    if (state.pose?.type === 'ref') fd.append('pose_label', composePoseLabel(state.pose));
    if (selTitle(state.smartOutfitImage)) fd.append('outfit_label', selTitle(state.smartOutfitImage));
    if (selTitle(state.composeImage3)) fd.append('image3_label', selTitle(state.composeImage3));
  }
  const submittedAt = performance.now();
  setGenerationSubmitFeedback('pending', '正在提交生成任务', mode);
  setWorkbenchStatus(mode, '提交中…');
  try {
    if (target) fd.append('target_image', await faceswapTargetFile(target));
    const submit = () => api('api/studio/jobs', { method: 'POST', body: fd });
    const res = await submit().catch(error => {
      if (useNowPay && error instanceof TypeError) return submit();
      throw error;
    });
    if (!res.job_id) throw new Error('未收到任务编号');
    const existing = state.workbenchJobs.get(res.job_id);
    if (existing) {
      existing.submittedAt = submittedAt;
    } else {
      state.workbenchJobs.set(res.job_id, { mode, submittedAt, job: { ...res, id: res.job_id, status: 'queued' } });
      state.jobQueue.push(res.job_id);
    }
    setWorkbenchStatus(mode, '');
    setGenerationSubmitFeedback('sent', '', mode);
    toast('✓ 已加入队列', 'ok');
    refreshWorkbenchActivity();
    if (!existing) pollJob(res.job_id);
  } catch (e) {
    const message = '提交失败：' + e.message;
    setGenerationSubmitFeedback('error', '', mode);
    toast(message, 'warn');
    setWorkbenchStatus(mode, message, true);
    refreshWorkbenchActivity();
    if (e.code === 'insufficient_quota') openNowPay();
  }
}
$('#generate').addEventListener('click', generate);

function resetProgress() {
  $('#gen-progress').hidden = true;
}
function updateProgress(job) {
  const el = $('#gen-progress');
  const items = job.items || [];
  const phase = items.some(item => item.status === 'running') ? '正在生成并回传' :
    items.every(item => item.status === 'pending') ? '正在准备生成环境' : '正在处理生成结果';
  const count = job.total > 1 ? ` · 已完成 ${job.done || 0}/${job.total}` : '';
  const submittedAt = state.workbenchJobs.get(job.id)?.submittedAt;
  // 优先用后端的生成起点：队列等待时间不该算进「已用时」，否则剩余时间会偏小
  const elapsedSec = Number.isFinite(job.eta?.elapsed) ? job.eta.elapsed
    : (Number.isFinite(submittedAt) ? (performance.now() - submittedAt) / 1000 : null);
  const elapsed = Number.isFinite(elapsedSec) ? ` · 已用时 ${Math.floor(elapsedSec)} 秒` : '';
  el.hidden = false;
  el.classList.add('is-indeterminate');
  el.querySelector('.genbar-track i').style.width = '';
  $('#gen-progress-text').textContent = phase + count + elapsed + etaSuffix(job, elapsedSec);
}
// 历史耗时最快 23 秒、最慢 113 秒，所以只给区间并明确写「预计」，不承诺具体秒数
function etaSuffix(job, elapsedSec) {
  const eta = job.eta;
  if (!eta || !Number.isFinite(eta.high) || !Number.isFinite(elapsedSec)) return '';
  const remainHigh = Math.max(0, Math.round(eta.high - elapsedSec));
  const remainLow = Math.max(0, Math.round(eta.low - elapsedSec));
  if (remainHigh <= 0) return ' · 预计即将完成';
  if (remainLow <= 0) return ` · 预计还需 ${remainHigh} 秒内`;
  return ` · 预计还需 ${remainLow}–${remainHigh} 秒`;
}
function preserveQueuePosition(job, previous) {
  if ((job.queue_revision ?? 0) < (previous?.queue_revision ?? 0)) {
    job.queue_order = previous.queue_order;
    job.queue_revision = previous.queue_revision;
  }
  return job;
}

async function pollJob(id) {
  if (!state.workbenchJobs.has(id)) return;
  try {
    const job = await api('api/jobs/' + id);
    const entry = state.workbenchJobs.get(id);
    if (!entry) return;
    if (previewedJob === id && $('#queue-task-preview').open) updateQueueTask(job, entry.mode);
    const st = job.status;
    if (isActiveJob(job)) {
      entry.job = preserveQueuePosition(job, entry.job);
      if (entry.mode === state.mode) refreshWorkbenchActivity();
      else renderJobQueue();
      setTimeout(() => pollJob(id), 2500);
      return;
    }
    if (state.cancelingJob === id) state.cancelingJob = null;
    state.jobQueue = state.jobQueue.filter(x => x !== id);
    state.workbenchJobs.delete(id);
    if (st === 'done') {
      const hasResult = renderResults(job, undefined, entry.mode);
      loadRecent(true);
      if (hasResult) showWorkbenchCompletion(job, entry);
      else setWorkbenchStatus(entry.mode, '没有结果');
    } else if (st === 'canceled') {
      setWorkbenchStatus(entry.mode, '已取消');
    } else {
      setWorkbenchStatus(entry.mode, job.error ? '生成失败：' + job.error : '生成失败', true);
    }
    refreshWorkbenchActivity();
  } catch (e) {
    if (state.workbenchJobs.has(id)) setTimeout(() => pollJob(id), 3000);
  }
}

function showWorkbenchCompletion(job, entry) {
  const done = `完成 · ${job.done}/${job.total}`;
  const seconds = job.timings?.total;
  const serverTime = Number.isFinite(seconds) ? ` · 服务器处理 ${seconds.toFixed(1)} 秒` : '';
  const image = state.mode === entry.mode && Number.isFinite(entry.submittedAt) ? $('#stage > img') : null;
  if (!image) {
    setWorkbenchStatus(entry.mode, done + serverTime);
    return;
  }
  setWorkbenchStatus(entry.mode, '正在加载图片…');
  const finish = (text, warning = false) => {
    if (state.resultsByMode.get(entry.mode)?.job?.id !== job.id) return;
    state.resultStatusByMode.set(entry.mode, { text, warning });
    if (state.mode === entry.mode) refreshWorkbenchActivity();
  };
  image.decode().then(() => {
    const seconds = (performance.now() - entry.submittedAt) / 1000;
    finish(image.isConnected ? `${done} · 提交到显示 ${seconds.toFixed(1)} 秒` : done + serverTime);
  }, () => finish(image.isConnected ? '生成完成，图片加载失败' + serverTime : done + serverTime, image.isConnected));
}

function isCompletedResultItem(item) {
  return item.status === 'done' && Boolean(item.file);
}

function renderResults(job, item = (job.items || []).find(isCompletedResultItem), mode = workbenchModeOf(job)) {
  if (!mode || !item) return false;
  renderResultFile(item.file, job, mode);
  return true;
}

function renderResultFile(file, job = null, mode = workbenchModeOf(job) || (isVideoFile(file) ? 'i2v' : null)) {
  if (!mode) return;
  state.resultsByMode.set(mode, { file, job });
  if (mode === state.mode) showWorkbenchResult();
}

function showWorkbenchResult() {
  const result = state.resultsByMode.get(state.mode);
  state.lastFile = result?.file || null;
  state.lastJob = result?.job || null;
  const file = state.lastFile;
  const isVideo = isVideoFile(file);
  const stage = $('#stage');
  delete stage.dataset.placeholder;
  stage.innerHTML = !file ? $('#stage-idle').innerHTML : isVideo
    ? '<div class="video-result-preview"><video class="nsfw-media" src="out/' + esc(file) + '" preload="metadata" playsinline></video><button type="button" class="video-result-play" aria-label="播放视频">▶</button><div class="video-result-caption"><span></span><button type="button" aria-label="放大视频">⛶</button></div></div>' 
    : '<img class="nsfw-media" src="out/' + esc(file) + '" alt="" title="点击查看">';
  $('#save-avatar').hidden = isVideo;
  $('#save-pose').hidden = isVideo;
  for (const id of ['continue-video', 'interpolate-video', 'add-chain']) $('#' + id).hidden = !isVideo;
  if (isVideo) {
    const video = $('#stage video');
    const caption = $('#stage .video-result-caption span');
    let size = '';
    const updateCaption = () => { caption.textContent = [videoDurationLabel(video.duration), size].filter(Boolean).join(' · '); };
    video.addEventListener('loadedmetadata', updateCaption, { once: true });
    if (video.readyState >= 1) updateCaption();
    fetch('out/' + file.split('/').map(encodeURIComponent).join('/'), { method: 'HEAD' })
      .then(response => {
        const bytes = Number(response.headers.get('Content-Length'));
        if (response.ok && bytes > 0 && caption.isConnected) {
          size = bytes >= 1000000 ? (bytes / 1000000).toFixed(1) + ' MB' : Math.ceil(bytes / 1000) + ' KB';
          updateCaption();
        }
      }).catch(() => {});
  }
  $('#result-acts').hidden = !file;
  updateFavoriteButton();
  updateChainUI();
}

function setLongVideoProgress(percent, text) {
  state.longVideoProgress = { percent, text };
  if (state.mode === 'i2v') refreshWorkbenchActivity();
}

function refreshWorkbenchActivity() {
  const ids = workbenchQueue();
  const runningId = workbenchCancelTarget();
  const running = runningId ? state.workbenchJobs.get(runningId).job : null;
  const waiting = workbenchWaiting();
  const longRunning = state.mode === 'i2v' && state.longRunning;
  const canceling = jobCancelPending(longRunning ? state.longJobId : workbenchCancelTarget()) ||
    (longRunning && state.longCancel && !state.longJobId);
  updateGeneratingUI();
  if (!state.lastFile) {
    const stage = $('#stage');
    const placeholder = canceling ? '正在取消…' : running || longRunning ? '正在生成…' : ids.length ? '等待生成…' : '';
    if (stage.dataset.placeholder !== placeholder) {
      stage.dataset.placeholder = placeholder;
      stage.innerHTML = placeholder
        ? '<div class="ph"><div class="spinner"></div>' + placeholder + '</div>'
        : $('#stage-idle').innerHTML;
    }
  }
  if (canceling) {
    resetProgress();
    renderWorkbenchStatus({ text: '正在取消…' });
    return;
  }
  if (longRunning && state.longVideoProgress) {
    const { percent, text } = state.longVideoProgress;
    $('#gen-progress').hidden = false;
    $('#gen-progress').classList.remove('is-indeterminate');
    $('#gen-progress .genbar-track i').style.width = percent.toFixed(1) + '%';
    $('#gen-progress-text').textContent = text;
    renderWorkbenchStatus({ text });
    return;
  }
  if (running) {
    updateProgress(running);
    renderWorkbenchStatus({ text: waiting.length ? `等待 ${waiting.length} 个` : '' });
    return;
  }
  resetProgress();
  // 队列透明度：排队时要告诉用户“为什么在等”，否则看起来像卡死
  const ahead = waiting.map(id => state.workbenchJobs.get(id)?.job?.queue_ahead).find(Boolean);
  renderWorkbenchStatus({ text: waiting.length ? (queueAheadText(ahead) || '排队中') : '' });
}

// "前面还有 1 人的 20 张 · 约 9 分钟"。只拿到计数，不涉及别人生成什么
function queueAheadText(ahead) {
  if (!ahead) return '';
  const parts = [];
  if (ahead.ahead_jobs > 0) parts.push(`${ahead.ahead_jobs} 个任务`);
  if (ahead.ahead_items > 0) parts.push(`${ahead.ahead_items} 张`);
  if (!parts.length) return '排队中';
  let text = '前面还有 ' + parts.join(' · ');
  if (ahead.estimated && Number.isFinite(ahead.eta_seconds) && ahead.eta_seconds > 0) {
    text += ' · 约 ' + humanWait(ahead.eta_seconds);
  } else if (ahead.eta_seconds === null || ahead.estimated === false) {
    text += ' · 时间待估';
  }
  return text;
}

function humanWait(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} 秒`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} 分钟`;
  const h = Math.floor(m / 60);
  return `${h} 小时 ${m % 60} 分`;
}
$('#dl').addEventListener('click', async () => {
  const file = state.lastFile;
  if (!file) return;
  try {
    const resp = await fetch('out/' + file);
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = String(file).split('/').pop() || 'image.png';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (e) { toast('下载失败：' + e.message); }
});
function isVideoFile(f) { return /\.(webm|mp4)$/i.test(f || ''); }
function videoDurationLabel(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  const whole = Math.round(seconds);
  return String(Math.floor(whole / 60)).padStart(2, '0') + ':' + String(whole % 60).padStart(2, '0');
}
function updateChainUI() {
  const files = state.videoChain;
  $('#chain-bar').hidden = state.mode !== 'i2v' || !files.length;
  $('#chain-count').textContent = '拼接队列（' + files.length + '）';
  $('#merge-chain').disabled = files.length < 2 || $('#merge-chain').dataset.busy === 'true';
  $('#chain-list').innerHTML = files.map((file, index) =>
    '<li><button type="button" class="chain-preview" data-chain-preview="' + index + '" aria-label="预览视频"><img class="nsfw-media" src="' + outputThumbUrl(file) + '" alt=""><span class="playbadge">▶</span></button><span class="chain-name">' + esc(file.split('/').pop()) + '</span><button type="button" class="mini" data-chain-remove="' + index + '" aria-label="从队列移除视频">移除</button></li>'
  ).join('');
  $('#add-chain').disabled = files.includes(state.lastFile);
}
function addVideoToChain(file) {
  if (!isVideoFile(file)) return;
  if (!state.videoChain.includes(file)) state.videoChain.push(file);
  updateChainUI();
}
function addCurrentToChain() { addVideoToChain(state.lastFile); }
function queueRecentVideo(button) {
  addVideoToChain(button.closest('.recent-item').dataset.file);
  toast('已加入拼接，共 ' + state.videoChain.length + ' 段');
}
$('#add-chain').addEventListener('click', () => {
  addCurrentToChain();
  toast('已加入拼接，共 ' + state.videoChain.length + ' 段');
});
$('#chain-list').addEventListener('click', event => {
  const preview = event.target.closest('[data-chain-preview]');
  const remove = event.target.closest('[data-chain-remove]');
  if (preview) {
    const file = state.videoChain[Number(preview.dataset.chainPreview)];
    if (file) openLightbox('out/' + file, '拼接队列', state.recentMap?.[file]);
  } else if (remove) {
    state.videoChain.splice(Number(remove.dataset.chainRemove), 1);
    updateChainUI();
  }
});
$('#clear-chain').addEventListener('click', () => {
  state.videoChain = [];
  updateChainUI();
  toast('已清空拼接列表');
});
$('#merge-chain').addEventListener('click', async () => {
  const files = [...state.videoChain];
  if (files.length < 2) { toast('至少需要两段视频'); return; }
  const btn = $('#merge-chain');
  btn.dataset.busy = 'true'; btn.disabled = true; btn.lastElementChild.textContent = '合并中…';
  try {
    const r = await api('api/video/concat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ files }),
    });
    state.videoChain = state.videoChain.filter(file => !files.includes(file));
    renderResultFile(r.file);
    loadRecent(true);
    toast(`已合并 ${files.length} 段 · ${r.duration.toFixed(1)} 秒`);
  } catch (e) {
    toast('合并失败：' + e.message);
  } finally {
    delete btn.dataset.busy; btn.lastElementChild.textContent = '合并';
    updateChainUI();
  }
});
$('#interpolate-video').addEventListener('click', async () => {
  if (!state.lastFile || !isVideoFile(state.lastFile)) { toast('当前不是视频'); return; }
  const btn = $('#interpolate-video');
  const fps = 48;
  const label = btn.lastElementChild;
  const file = state.lastFile;
  const token = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, '0')).join('');
  btn.disabled = true;
  btn.setAttribute('aria-busy', 'true');
  label.textContent = '补帧中 0%';
  let percent = 0, polling = false, active = true;
  const timer = setInterval(async () => {
    if (polling) return;
    polling = true;
    try {
      const status = await api('api/video/interpolate/progress/' + token);
      if (active && status.percent > percent) {
        percent = status.percent;
        label.textContent = '补帧中 ' + percent + '%';
      }
    } catch (error) {
      // The generation request still reports completion or failure.
    } finally {
      polling = false;
    }
  }, 650);
  try {
    const r = await api('api/video/interpolate', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ file, fps, progress_token: token }),
    });
    renderResultFile(r.file);
    loadRecent(true);
    toast(`已补帧到 ${fps}fps`);
  } catch (e) {
    toast('补帧失败：' + e.message);
  } finally {
    active = false;
    clearInterval(timer);
    btn.removeAttribute('aria-busy');
    btn.disabled = false;
    label.textContent = '补帧';
  }
});
async function captureLastFrame(file) {
  const v = document.createElement('video');
  v.src = 'out/' + file;
  v.muted = true; v.playsInline = true;
  await new Promise((res, rej) => { v.onloadedmetadata = res; v.onerror = rej; });
  v.currentTime = Math.max(0, (v.duration || 0) - 0.04);
  await new Promise((res) => { v.onseeked = res; });
  const c = document.createElement('canvas');
  c.width = v.videoWidth; c.height = v.videoHeight;
  c.getContext('2d').drawImage(v, 0, 0);
  const blob = await new Promise((r) => c.toBlob(r, 'image/png'));
  if (!blob) throw new Error('无法截取尾帧');
  return new File([blob], `lastframe_${Date.now()}.png`, { type: 'image/png' });
}
async function waitJobDone(id, onUpdate) {
  for (;;) {
    const job = await api('api/jobs/' + id);
    onUpdate?.(job);
    if (['done', 'failed', 'canceled'].includes(job.status)) return job;
    await new Promise((r) => setTimeout(r, 3000));
  }
}
$('#continue-video').addEventListener('click', async () => {
  if (!state.lastFile) return;
  addCurrentToChain();
  try {
    const file = await captureLastFrame(state.lastFile);
    state.i2vEndImage = null;
    idbDel('i2vEndImage');
    setUpload('i2vImage', file);
    setMode('i2v');
    renderPreviews();
    updateHint();
    toast('已用尾帧作为新首帧，检查提示词后点生成');
  } catch (e) { toast('截取尾帧失败：' + e.message); }
});
function updateFavoriteButton() {
  const saved = Boolean(state.lastFile && state.favorites.some(item => item.file === state.lastFile));
  const button = $('#fav');
  button.classList.toggle('is-favorite', saved);
  button.setAttribute('aria-pressed', String(saved));
  $('#fav-label').textContent = saved ? '已收藏' : '收藏';
  const file = lightboxFavoriteFile();
  const heart = $('#lb-favorite');
  const lightboxSaved = Boolean(file && state.favorites.some(item => item.file === file));
  heart.hidden = !file;
  heart.setAttribute('aria-pressed', String(lightboxSaved));
  heart.title = lightboxSaved ? '取消收藏' : '收藏';
  for (const card of $$('.history-tile[data-file]')) {
    const saved = state.favorites.some(item => item.file === card.dataset.file);
    setHistoryHeart(card.querySelector('.history-heart'), saved);
  }
}

function lightboxFavoriteFile() {
  if (!lbWatermarkedSrc) return '';
  const outputPath = new URL('out/', document.baseURI).pathname;
  const file = new URL(lbWatermarkedSrc).pathname.slice(outputPath.length);
  try { return decodeURIComponent(file); } catch { return file; }
}

function favoritesStorageKey() {
  return 'studio.favorites.' + (currentUser ? currentUser.id : 'anon');
}

function loadFavoritesForUser() {
  try {
    state.favorites = JSON.parse(readScopedRaw('studio.favorites.') || '[]');
  } catch (e) {
    state.favorites = [];
  }
  updateFavoriteButton();
  if (state.view === 'favorites') renderFavorites();
}

function saveFavorites() {
  state.favorites = state.favorites.slice(0, 200);
  try { localStorage.setItem(favoritesStorageKey(), JSON.stringify(state.favorites)); } catch (e) { /* 忽略 */ }
  updateFavoriteButton();
}

function toggleFavorite(file, jobId) {
  if (!file) return;
  const saved = state.favorites.some(item => item.file === file);
  if (saved) {
    state.favorites = state.favorites.filter(item => item.file !== file);
  } else {
    state.favorites.unshift({ file, job: jobId || file.split('/')[0], time: Date.now() });
  }
  saveFavorites();
  if (state.view === 'favorites') renderFavorites();
  toast(saved ? '已取消收藏' : '已收藏');
}

$('#fav').addEventListener('click', () => toggleFavorite(state.lastFile, state.lastJob?.id));
$('#lb-favorite').addEventListener('click', () => {
  toggleFavorite(lightboxFavoriteFile(), lbCtx?.job?.id);
});
async function saveToLibrary(type) {
  if (!state.lastFile) return;
  const [jobId, ...rest] = state.lastFile.split('/');
  try {
    const r = await api('api/library/save', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type, job_id: jobId, file: rest.join('/') }) });
    toast(type === 'avatar' ? '已存入头像库' : '已存入姿势库');
    if (type === 'avatar') { state.portraits = []; }
    else { state.poses = []; }
  } catch (e) { toast('入库失败：' + e.message); }
}
$('#save-avatar').addEventListener('click', () => saveToLibrary('avatar'));
$('#save-pose').addEventListener('click', () => saveToLibrary('pose'));

const jobsCacheMap = new Map();
function fetchJobs(force, limit = 0) {
  const key = limit > 0 ? String(limit) : 'all';
  if (!force && jobsCacheMap.has(key)) return jobsCacheMap.get(key);
  const url = limit > 0 ? ('api/jobs?limit=' + encodeURIComponent(limit)) : 'api/jobs';
  const request = api(url).catch(e => {
    if (jobsCacheMap.get(key) === request) jobsCacheMap.delete(key);
    throw e;
  });
  jobsCacheMap.set(key, request);
  setTimeout(() => { if (jobsCacheMap.get(key) === request) jobsCacheMap.delete(key); }, 3000);
  return request;
}
let recentLoadId = 0;
let recentByMode = new Map();
let recentGeneratedImages = new Map();
async function loadRecent(force = false) {
  const loadId = ++recentLoadId;
  try {
    const jobs = await fetchJobs(force, 120);
    if (loadId !== recentLoadId) return;
    const groups = new Map();
    const images = new Map();
    for (const job of jobs) {
      // 「最近生成」只放自己的作品。
      // 管理员在 api/jobs 里会拿到所有人的任务，但那个"能看别人"的差别只属于
      // 生成队列和生成记录（那边有「他人 · 邮箱」标记）；最近生成属于工作台里的
      // 个人面板，混进来别人的图只会多出一串与自己无关的缩略图。
      if (job && job.is_mine === false) continue;
      const mode = workbenchModeOf(job);
      if (mode && !groups.has(mode)) groups.set(mode, new Map());
      const files = groups.get(mode);
      for (const item of job.items || []) {
        if (!isCompletedResultItem(item)) continue;
        const file = item.file;
        const entry = { job, item };
        if (images.size < 64 && /\.(png|jpe?g|webp)$/i.test(file) && !images.has(file)) images.set(file, entry);
        if (files && isVideoFile(file) === (mode === 'i2v') && !files.has(file)) files.set(file, entry);
      }
    }
    recentByMode = groups;
    recentGeneratedImages = images;
    renderRecentForMode();
  } catch (e) { /* 忽略 */ }
}

function openQueuePreview() {
  const dialog = $('#queue-preview');
  if (!dialog.open) dialog.showModal();
  renderJobQueue();
  restoreWorkbenchJobs();
}
$('#queue-more').addEventListener('click', openQueuePreview);
$('#queue-preview-close').addEventListener('click', () => $('#queue-preview').close());
function renderRecentForMode() {
  const files = recentByMode.get(state.mode);
  const latest = files ? [...files.keys()].slice(0, 64) : [];
  const isVideo = state.mode === 'i2v';
  state.recentImages = isVideo ? [...recentGeneratedImages.keys()] : latest;
  state.recentVideos = isVideo ? latest : [];
  const entries = latest.map(file => [file, files.get(file)]);
  if (isVideo) entries.push(...recentGeneratedImages);
  state.recentMap = Object.fromEntries(entries);
  renderRecentGrids();
}
function renderRecentItem(file, firstFrame) {
  const video = isVideoFile(file);
  const seconds = Number(state.recentMap?.[file]?.job?.meta?.duration);
  const duration = video ? videoDurationLabel(seconds) : '';
  const preview = '<div class="recent-preview"><img class="nsfw-media" loading="lazy" src="' + outputThumbUrl(file) + '" data-file="' + esc(file) + '" alt="">' +
    (video ? '<span class="playbadge">▶</span>' : '') +
    (duration ? '<span class="recent-duration">' + duration + '</span>' : '') + '</div>';
  const action = firstFrame ? '<button type="button" class="mini recent-action recent-first-frame">用作首帧</button>' :
    video ? '<button type="button" class="mini recent-action recent-add-chain">加入拼接</button>' : '';
  // 不在这里挂「他人 · 邮箱」：loadRecent 已经只收自己的任务（见上）。
  return '<div class="recent-item" data-file="' + esc(file) + '">' + preview + action + '</div>';
}

let recentFrameRequest = 0;
async function useRecentImageAsFirstFrame(button) {
  if (state.mode !== 'i2v') return;
  const file = button.closest('.recent-item').dataset.file;
  if (!recentGeneratedImages.has(file)) return;
  const current = state.i2vImage;
  const request = ++recentFrameRequest;
  button.disabled = true;
  button.textContent = '正在导入…';
  try {
    const image = await fetchMaterialFile('out/' + file.split('/').map(encodeURIComponent).join('/'), file.split('/').at(-1));
    if (request !== recentFrameRequest || state.i2vImage !== current || state.mode !== 'i2v') return;
    setUpload('i2vImage', image, null, file);
    lastUploadKind = 'i2vImage';
    renderPreviews();
    updateHint();
    if (button.closest('#recent-modal')) {
      closeRecentModal();
      $('#recent-images-more').focus({ preventScroll: true });
    }
    toast('已用作首帧');
  } catch (error) {
    if (request === recentFrameRequest && state.mode === 'i2v') toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = '用作首帧';
  }
}
function renderRecentGrids() {
  const render = (sel, arr, btnSel, limit, firstFrame = false) => {
    const box = $(sel), btn = $(btnSel);
    if (!box) return;
    box.innerHTML = arr.slice(0, limit).map(file => renderRecentItem(file, firstFrame)).join('') ||
      '<div class="empty" style="grid-column:1/-1">暂无</div>';
    if (btn) {
      btn.hidden = arr.length <= limit;
      btn.textContent = '更多';
    }
  };
  render('#recent-images', state.recentImages || [], '#recent-images-more', state.mode === 'i2v' ? 4 : 8, state.mode === 'i2v');
  render('#recent-videos', state.recentVideos || [], '#recent-videos-more', 4);
}
function openRecentModal(kind) {
  const list = kind === 'videos' ? (state.recentVideos || []) : (state.recentImages || []);
  if (!list.length) return;
  const grid = $('#recent-modal-grid');
  grid.dataset.kind = kind;
  $('#recent-modal-title').textContent = kind === 'videos' ? '最近生成 · 视频' : '最近生成 · 图片';
  grid.innerHTML = list.map(file => renderRecentItem(file, kind === 'images' && state.mode === 'i2v')).join('');
  $('#recent-modal').hidden = false;
}
function closeRecentModal() { $('#recent-modal').hidden = true; }
$('#recent-images-more').addEventListener('click', () => openRecentModal('images'));
$('#recent-videos-more').addEventListener('click', () => openRecentModal('videos'));
$('#recent-modal-close').addEventListener('click', closeRecentModal);
$('#recent-modal').addEventListener('click', e => { if (e.target.id === 'recent-modal') closeRecentModal(); });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('#recent-modal').hidden) closeRecentModal();
});
$('#recent-modal-grid').addEventListener('click', e => {
  const queueButton = e.target.closest('.recent-add-chain');
  if (queueButton) { queueRecentVideo(queueButton); return; }
  const useButton = e.target.closest('.recent-first-frame');
  if (useButton) {
    useRecentImageAsFirstFrame(useButton);
    return;
  }
  const item = e.target.closest('[data-file]');
  if (!item) return;
  const f = item.dataset.file;
  const kind = $('#recent-modal-grid').dataset.kind;
  const list = kind === 'videos' ? (state.recentVideos || []) : (state.recentImages || []);
  const navList = list.map(file => ({ url: 'out/' + file, cap: '最近生成', ctx: state.recentMap ? state.recentMap[file] : null }));
  const idx = list.indexOf(f);
  closeRecentModal();
  openLightbox('out/' + f, '最近生成', state.recentMap ? state.recentMap[f] : null, false,
    idx >= 0 ? { list: navList, index: idx } : null);
});

/* ---------- 历史 / 收藏 ---------- */
const HISTORY_PAGE = 24;
const historySelection = new Set();
let historyLayout = 'grid';
let historyBatch = false;
let historyDeleting = false;
let historyAllTags = false;

function updateHistoryTotals() {
  const rows = state.historyRows;
  const modeCounts = new Map();
  let videos = 0;
  for (const row of rows) {
    if (isVideoFile(row.file)) videos++;
    const mode = historyModeOf(row);
    modeCounts.set(mode, (modeCounts.get(mode) || 0) + 1);
  }
  $('#history-total').textContent = rows.length;
  $('#history-image-total').textContent = rows.length - videos;
  $('#history-video-total').textContent = videos;
  for (const metric of $$('#view-history [data-history-total-mode]')) {
    metric.textContent = modeCounts.get(metric.dataset.historyTotalMode) || 0;
  }
}

async function loadHistory() {
  try {
    const list = await fetchJobs();
    const rows = [];
    list.forEach(j => (j.items || []).forEach(it => {
      if (it.status === 'done' && it.file) {
        rows.push({ id: j.id, mode: j.mode || j.route || '', route: j.route || '',
                    created: j.created || '', file: it.file, secs: it.gen_seconds,
                    job: j, item: it });
      }
    }));
    state.historyRows = rows;
    state.historyLoadError = false;
    updateHistoryTotals();
    renderHistoryPromptFilter();
    renderHistory();
    loadHistoryStats();
  } catch (e) {
    state.historyLoadError = true;
    renderHistory();
  }
}
async function loadHistoryStats() {
  try {
    const { scope, by_media: { images, i2v } = {} } = await api('api/timings/stats');
    const summary = (stats, unit) => stats?.count
      ? `样本 ${stats.count} ${unit} · 平均 ${stats.avg}s · 中位 ${stats.median}s · P90 ${stats.p90}s`
      : '暂无耗时样本';
    $('#history-stats-scope').textContent = scope === 'all' ? '全站记录' : '你的记录';
    $('#history-image-stats').textContent = summary(images, '张');
    $('#history-video-stats').textContent = summary(i2v, '段');
    $('#history-performance').hidden = !images?.count && !i2v?.count;
  } catch (e) { /* 忽略 */ }
}
function historyTemplateOf(r) {
  const t = (r.job && (r.job.prompt_template || (r.job.meta || {}).prompt_template))
    || (r.item && r.item.prompt_template) || '';
  return String(t).replace(/（已修改）$/, '');
}
const HISTORY_MODES = [
  ['edit', '智能换衣'], ['faceswap', '智能换脸'],
  ['smart_pose', '智能姿势'], ['compose', '自由组合'], ['i2v', '图生视频'],
];
function historyModeOf(row) {
  const job = row.job || {};
  const mode = job.mode || '';
  const route = job.route || '';
  if (mode === 'i2v' || route === 'i2v' || route === 'merge' || route === 'interp') return 'i2v';
  if (mode === 'faceswap' || route === 'faceswap') return 'faceswap';
  if (mode === 'smart_pose' || route === 'pose' || route === 'vnccs') return 'smart_pose';
  if (mode === 'edit' || route === 'edit') return 'edit';
  if (mode === 'compose' || String(route).startsWith('compose') || route === 't2i') return 'compose';
  return 'other';
}
function historyTitle(row) {
  const meta = row.job.meta || {};
  const title = row.item.title || meta.title || historyTemplateOf(row)
    || row.item.prompt_user || meta.prompt || row.item.prompt;
  return String(title || '').trim().replace(/\s+/g, ' ')
    || (HISTORY_MODES.find(([key]) => key === historyModeOf(row))?.[1] ?? row.id);
}
function historyDateKey(value) {
  return /^\d{4}-\d{2}-\d{2}/.exec(String(value || ''))?.[0] || '';
}
function historyDayAgo(days) {
  const date = new Date();
  date.setDate(date.getDate() - days);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}
function historyPageReset() {
  state.historyImagePage = 1;
  state.historyVideoPage = 1;
  historySelection.clear();
}
function historyMediaRows() {
  const isVideo = state.historyMedia === 'videos';
  const mode = state.historyMode;
  return state.historyRows.filter(row => isVideoFile(row.file) === isVideo
    && (mode === 'all' || historyModeOf(row) === mode));
}
function setHistoryMedia(media, mode = 'all') {
  if (state.historyMedia !== media || state.historyMode !== mode) historyPageReset();
  state.historyMedia = media;
  state.historyMode = mode;
  $('#history-image-section').hidden = media !== 'images';
  $('#history-video-section').hidden = media !== 'videos';
  $$('#history-media-options button').forEach(button => {
    const active = button.dataset.historyMedia === media;
    button.classList.toggle('on', active);
    button.setAttribute('aria-pressed', String(active));
  });
  $$('#history-metrics button[data-history-mode]').forEach(button => {
    const active = button.dataset.historyMode === mode && (mode !== 'all' || media === 'images');
    button.setAttribute('aria-pressed', String(active));
  });
  renderHistoryPromptFilter();
  renderHistory();
}
function historyChipCount(count) {
  const value = document.createElement('span');
  value.className = 'history-chip-count';
  value.textContent = count;
  return value;
}
$('#history-media-options').addEventListener('click', event => {
  const button = event.target.closest('button[data-history-media]');
  if (button) setHistoryMedia(button.dataset.historyMedia);
});
$('#history-metrics').addEventListener('click', event => {
  const button = event.target.closest('button[data-history-mode]');
  if (!button) return;
  const mode = button.dataset.historyMode;
  if (mode === 'all') {
    state.historyPromptFilters = { images: '', videos: '' };
    $('#history-search').value = '';
    const time = $('#history-time-filter');
    setHistoryDropdownValue(time, $('#history-time-options [data-value="all"]'));
    historyPageReset();
  }
  setHistoryMedia(mode === 'i2v' ? 'videos' : 'images', mode);
});

function renderHistoryPromptFilter() {
  const rows = historyMediaRows();
  const counts = new Map();
  let none = 0;
  rows.forEach(r => {
    const t = historyTemplateOf(r);
    if (t) counts.set(t, (counts.get(t) || 0) + 1);
    else none++;
  });
  const opts = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh'));
  if (none) opts.push(['__none__', none]);
  let cur = state.historyPromptFilters[state.historyMedia];
  if (cur !== '__none__' && !counts.has(cur)) cur = '';
  if (cur === '__none__' && !none) cur = '';
  state.historyPromptFilters[state.historyMedia] = cur;
  const main = $('#history-main-tags');
  const extra = $('#history-extra-tags');
  const more = $('#history-more-tags');
  const chip = (label, value, count) => {
    const b = document.createElement('button');
    const text = document.createElement('span');
    text.className = 'history-tag-label';
    text.textContent = label;
    b.type = 'button';
    b.title = label;
    b.append(text, ' ', historyChipCount(count));
    b.dataset.tpl = value;
    b.className = 'history-tag';
    b.classList.toggle('on', value === cur);
    b.setAttribute('aria-pressed', String(value === cur));
    return b;
  };
  const primary = opts.slice(0, 8);
  const secondary = opts.slice(8);
  if (!historyAllTags && cur) {
    const index = secondary.findIndex(([tag]) => tag === cur);
    if (index !== -1) secondary[index] = primary.splice(7, 1, secondary[index])[0];
  }
  const tagChip = ([tag, count]) => chip(tag === '__none__' ? '未标注' : tag, tag, count);
  main.replaceChildren(chip('全部', '', rows.length), ...primary.map(tagChip));
  const expanded = historyAllTags && secondary.length > 0;
  more.hidden = !secondary.length;
  more.setAttribute('aria-expanded', String(expanded));
  more.querySelector('span').textContent = expanded ? '收起标签' : '更多标签';
  extra.hidden = !expanded;
  extra.replaceChildren(...(expanded ? secondary.map(tagChip) : []));
}
function openMetaModal(job, item) {
  const m = job.meta || {};
  const p = job.params || {};
  const route = job.route || m.route || '';
  const isVideo = route === 'i2v' || route === 'merge' || route === 'interp';
  const rows = [
    ['任务', job.id],
    ['时间', job.created],
    ['提示词模板', m.prompt_template || job.prompt_template],
    ['路线', m.route || job.route],
    ['模式', m.mode || job.mode],
    ['尺寸', (m.width || p.width) && (m.height || p.height)
      ? `${m.width || p.width} × ${m.height || p.height}` : (m.ratio || '')],
  ];
  if (isVideo) {
    rows.push(
      ['视频模型', videoModelName(m.video_model)],
      ['视频尺寸', m.video_size],
      ['画面方向', m.orientation === 'portrait' ? '竖屏' : m.orientation === 'square' ? '方形'
        : m.orientation === 'landscape' ? '横屏' : m.orientation],
      ['视频时长', m.duration ? `${m.duration} 秒` : ''],
      ['帧数', m.length],
      ['拼接来源', Array.isArray(m.sources) ? `${m.sources.length} 段` : ''],
      ['补帧帧率', m.fps ? `${m.fps}fps` : ''],
    );
  }
  rows.push(
    ['步数', m.steps != null ? m.steps : p.steps],
    ['CFG', isVideo ? null : (m.cfg ?? p.cfg)],
    ['LoRA', m.lora || p.lora],
    ['LoRA 强度', m.lora_strength != null ? m.lora_strength : p.lora_strength],
    ['底模', modelDisplayName(m.model || p.model, m.model_key || p.model_key)],
    ['Seed', item && item.seed != null ? item.seed : m.seed],
    ['头像', m.identity_label || m.identity],
    ['姿势', m.pose_label || m.pose],
    ['原图', m.source_label || m.source],
    ['目标照片', m.target_label || m.target],
    ['服装参考', m.outfit_label || m.image3_label || m.outfit_ref],
  );
  const shown = rows.filter(([, v]) => v !== undefined && v !== null && v !== '');
  const prompt = (item && (item.prompt_final || item.prompt_user)) || m.prompt || '';
  const body = $('#meta-body');
  body.innerHTML = shown.map(([k, v]) =>
    `<div class="mrow"><span>${esc(k)}</span><b>${esc(String(v))}</b></div>`).join('') +
    (prompt ? `<div class="mprompt"><span class="hint">提示词</span><pre>${esc(prompt)}</pre></div>` : '');
  $('#meta-modal').hidden = false;
}
$('#meta-close').addEventListener('click', () => { $('#meta-modal').hidden = true; });
$('#meta-modal').addEventListener('click', e => { if (e.target.id === 'meta-modal') $('#meta-modal').hidden = true; });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('#meta-modal').hidden) $('#meta-modal').hidden = true;
});
function refreshHistoryAfterDeletion() {
  jobsCacheMap.clear();
  loadRecent(true);
  updateHistoryTotals();
  renderHistoryPromptFilter();
  renderHistory();
  loadHistoryStats();
}

async function deleteHistoryRow(row, confirmOther = false) {
  const payload = { job_id: row.id, file: row.file };
  if (confirmOther) payload.confirm_other = true;
  await api('api/history/delete', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  state.historyRows = state.historyRows.filter(item => item.id !== row.id || item.file !== row.file);
  historySelection.delete(row.file);
  const mode = workbenchModeOf(row.job);
  if (state.resultsByMode.get(mode)?.file === row.file) {
    state.resultsByMode.delete(mode);
    state.resultStatusByMode.delete(mode);
    try { localStorage.removeItem(resultStorageKey(mode)); } catch { /* 浏览器可能禁用存储 */ }
    if (mode === state.mode) {
      showWorkbenchResult();
      refreshWorkbenchActivity();
    }
  }
  const remaining = state.favorites.filter(item => item.file !== row.file);
  if (remaining.length !== state.favorites.length) {
    state.favorites = remaining;
    saveFavorites();
  }
}

function canSelectHistoryRow(row) {
  return row.job.is_mine !== false || currentUser?.role === 'admin';
}

function historyPageSelectors() {
  return $$('#history-' + state.historyMedia + ' .history-selector:not([hidden]) input');
}

function updateHistoryBatch() {
  $('#history-batch').setAttribute('aria-pressed', String(historyBatch));
  $('#history-batch span').textContent = historyBatch ? '退出批量管理' : '批量管理';
  $('#history-batch-bar').hidden = !historyBatch;
  if (!historyBatch) return;
  const selectors = historyPageSelectors();
  selectors.forEach(input => { input.disabled = historyDeleting; });
  const count = historySelection.size;
  $('#history-selection-count').textContent = count ? '已选 ' + count + ' 项'
    : selectors.length ? '未选作品' : '没有可选作品';
  $('#history-select-page').disabled = historyDeleting || !selectors.some(input => !input.checked);
  $('#history-clear-page').disabled = historyDeleting || !selectors.some(input => input.checked);
  $('#history-delete-selected').disabled = historyDeleting || count === 0;
}

function setHistoryHeart(heart, saved) {
  heart.setAttribute('aria-pressed', String(saved));
  heart.title = saved ? '取消收藏' : '收藏';
}

function historyTile(row, navList, navIndex) {
  const tile = document.createElement('article');
  tile.className = 'tile history-tile';
  tile.dataset.file = row.file;
  const open = () => openQueueTask({
    job: row.job, mode: historyModeOf(row), focusFile: row.file, fromHistory: true, navList, navIndex,
  });
  const title = historyTitle(row);
  const mode = historyModeOf(row);
  const label = HISTORY_MODES.find(([key]) => key === mode)?.[1] || '其他';
  const time = String(row.created).match(/(?:T| )(\d{2}:\d{2})/)?.[1] || '时间未知';
  const other = row.job.is_mine === false;
  tile.innerHTML =
    '<div class="history-photo"><button type="button" class="history-photo-open">' +
      '<img class="nsfw-media" loading="lazy" alt=""></button>' +
    '<span class="history-mode-badge"></span><label class="history-selector" hidden><input type="checkbox" class="history-select">' +
      '<svg class="studio-icon" aria-hidden="true"><use href="#studio-check"></use></svg></label></div>' +
    '<div class="history-tile-info"><div class="history-tile-heading"><b class="history-title"></b></div><div class="history-tile-footer">' +
      '<span class="history-time"><svg class="studio-icon" aria-hidden="true"><use href="#studio-clock"></use></svg></span>' +
      '<button type="button" class="history-heart" aria-label="收藏" title="收藏"><svg class="studio-icon" aria-hidden="true"><use href="#studio-heart"></use></svg></button>' +
      '<details class="history-tile-menu"><summary aria-label="作品操作" title="作品操作"></summary>' +
      '<div><button type="button" data-meta>查看详情</button><button type="button" data-delete>删除作品</button></div></details></div></div>';
  const preview = tile.querySelector('.history-photo-open');
  preview.querySelector('img').src = outputThumbUrl(row.file);
  const badge = tile.querySelector('.history-mode-badge');
  badge.textContent = label;
  if (isVideoFile(row.file)) {
    const play = document.createElement('span');
    play.className = 'playbadge';
    play.textContent = '▶';
    play.setAttribute('aria-hidden', 'true');
    preview.appendChild(play);
  }
  const titleEl = tile.querySelector('.history-title');
  titleEl.textContent = title;
  titleEl.title = title;
  if (other) {
    const owner = document.createElement('span');
    owner.className = 'history-owner-tag';
    owner.textContent = '他人';
    owner.title = '作者 · ' + (row.job.owner || '未知');
    owner.setAttribute('aria-label', owner.title);
    titleEl.after(owner);
  }
  tile.querySelector('.history-time').append(time);
  const heart = tile.querySelector('.history-heart');
  setHistoryHeart(heart, state.favorites.some(item => item.file === row.file));
  heart.onclick = () => toggleFavorite(row.file, row.id);
  const select = tile.querySelector('.history-select');
  const selectable = historyBatch && canSelectHistoryRow(row);
  select.parentElement.hidden = !selectable;
  select.checked = historySelection.has(row.file);
  select.setAttribute('aria-label', '选中「' + title + '」');
  preview.setAttribute('aria-label', selectable ? '选择「' + title + '」' : '查看「' + title + '」的任务详情');
  preview.onclick = selectable ? () => select.click() : open;
  const syncSelected = () => {
    tile.classList.toggle('is-selected', select.checked);
    if (selectable) preview.setAttribute('aria-pressed', String(select.checked));
  };
  syncSelected();
  select.onchange = () => {
    if (select.checked) historySelection.add(row.file);
    else historySelection.delete(row.file);
    syncSelected();
    updateHistoryBatch();
  };
  const menu = tile.querySelector('details');
  tile.querySelector('[data-meta]').onclick = () => { menu.open = false; open(); };
  tile.querySelector('[data-delete]').onclick = async () => {
    menu.open = false;
    if (!confirm(other ? '删除其他用户的作品？此操作不可恢复。' : '删除这条记录和作品？此操作不可恢复。')) return;
    try {
      await deleteHistoryRow(row, other);
      refreshHistoryAfterDeletion();
      toast('已删除');
    } catch (error) { toast('删除失败：' + error.message, 'warn'); }
  };
  return tile;
}
function renderHistoryGroup(boxSel, pagerSel, rows, pageKey) {
  const box = $(boxSel);
  box.dataset.layout = historyLayout;
  box.replaceChildren();
  if (!rows.length) {
    box.innerHTML = '<p class="empty">暂无符合条件的作品</p>';
    renderPager($(pagerSel), 0, 1, HISTORY_PAGE, () => {});
    return;
  }
  const pages = Math.ceil(rows.length / HISTORY_PAGE);
  state[pageKey] = Math.min(state[pageKey], pages);
  const navList = rows.map(row => ({ url: 'out/' + row.file, cap: row.id, ctx: { job: row.job, item: row.item } }));
  const grouped = new Map();
  const dayCounts = new Map();
  const offset = (state[pageKey] - 1) * HISTORY_PAGE;
  rows.forEach(row => {
    const day = historyDateKey(row.created);
    dayCounts.set(day, (dayCounts.get(day) || 0) + 1);
  });
  rows.slice(offset, offset + HISTORY_PAGE).forEach((row, index) => {
    const day = historyDateKey(row.created);
    if (!grouped.has(day)) grouped.set(day, []);
    grouped.get(day).push(historyTile(row, navList, offset + index));
  });
  for (const [day, tiles] of grouped) {
    const group = document.createElement('section');
    group.className = 'history-date-group';
    const heading = document.createElement('h2');
    const dateText = day ? Number(day.slice(5, 7)) + '月' + Number(day.slice(8)) + '日' : '时间未知';
    heading.textContent = day === historyDayAgo(0) ? '今天' : day === historyDayAgo(1) ? '昨天' : dateText;
    const detail = document.createElement('span');
    const unit = state.historyMedia === 'videos' ? '段' : '张';
    detail.textContent = (heading.textContent === dateText ? '' : dateText + ' · ') + '共 ' + dayCounts.get(day) + ' ' + unit;
    heading.append(detail);
    const grid = document.createElement('div');
    grid.className = 'history-day-grid';
    grid.append(...tiles);
    group.append(heading, grid);
    box.append(group);
  }
  renderPager($(pagerSel), rows.length, state[pageKey], HISTORY_PAGE, page => {
    state[pageKey] = page;
    renderHistory();
    $('#view-history').scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}
function renderHistory() {
  const media = state.historyMedia;
  const box = '#history-' + media;
  const pager = box + '-pager';
  if (state.historyLoadError) {
    $(box).innerHTML = '<p class="empty">生成记录加载失败</p>';
    $(pager).replaceChildren();
    $('#history-count').textContent = '';
    updateHistoryBatch();
    return;
  }
  const tag = state.historyPromptFilters[media];
  const query = $('#history-search').value.trim().toLowerCase();
  const time = $('#history-time-filter').dataset.value;
  const since = time === 'all' ? '' : historyDayAgo(time === 'today' ? 0 : Number(time) - 1);
  const oldest = $('#history-sort').dataset.value === 'oldest';
  const rows = historyMediaRows().filter(row => {
    const template = historyTemplateOf(row);
    if (tag && (tag === '__none__' ? template : template !== tag)) return false;
    if (since && historyDateKey(row.created) < since) return false;
    return !query || [historyTitle(row), template, row.id].some(value => String(value).toLowerCase().includes(query));
  });
  rows.sort((a, b) => (oldest ? 1 : -1) *
    String(a.created).replace(' ', 'T').localeCompare(String(b.created).replace(' ', 'T')));
  $('#history-count').textContent = '找到 ' + rows.length + ' 项作品';
  renderHistoryGroup(box, pager, rows, media === 'images' ? 'historyImagePage' : 'historyVideoPage');
  updateHistoryBatch();
}
$('#history-prompt-buttons').addEventListener('click', event => {
  const button = event.target.closest('button[data-tpl]');
  if (!button) return;
  const tag = button.dataset.tpl;
  state.historyPromptFilters[state.historyMedia] = tag;
  historyPageReset();
  renderHistoryPromptFilter();
  $$('#history-prompt-buttons [data-tpl]').find(item => item.dataset.tpl === tag)?.focus({ preventScroll: true });
  renderHistory();
});
$('#history-more-tags').addEventListener('click', () => {
  historyAllTags = !historyAllTags;
  renderHistoryPromptFilter();
});
$('#history-search').addEventListener('input', () => { historyPageReset(); renderHistory(); });

function setHistoryDropdownValue(trigger, option) {
  trigger.dataset.value = option.dataset.value;
  trigger.querySelector('span').textContent = option.textContent;
  for (const item of option.parentElement.children) {
    item.setAttribute('aria-checked', String(item === option));
  }
}
for (const dropdown of $$('.history-dropdown')) {
  const trigger = dropdown.querySelector('.history-dropdown-trigger');
  const menu = dropdown.querySelector('.history-dropdown-menu');
  const items = [...menu.children];
  const setOpen = (open, focusItem) => {
    trigger.setAttribute('aria-expanded', String(open));
    menu.hidden = !open;
    if (open) {
      dropdown.classList.remove('opens-up');
      const rect = menu.getBoundingClientRect();
      dropdown.classList.toggle('opens-up', rect.bottom > window.innerHeight && rect.top > window.innerHeight - rect.top);
    }
    focusItem?.focus();
  };
  const selected = () => items.find(item => item.dataset.value === trigger.dataset.value);
  trigger.addEventListener('click', () => setOpen(menu.hidden, menu.hidden ? selected() : trigger));
  menu.addEventListener('click', event => {
    const option = event.target.closest('[role="menuitemradio"]');
    if (!option) return;
    setHistoryDropdownValue(trigger, option);
    setOpen(false, trigger);
    historyPageReset();
    renderHistory();
  });
  dropdown.addEventListener('keydown', event => {
    const { key } = event;
    if (key === 'Escape' || key === 'Tab') {
      if (menu.hidden) return;
      if (key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
      }
      setOpen(false, trigger);
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) return;
    event.preventDefault();
    const index = items.indexOf(document.activeElement);
    if (key === 'Home' || key === 'End' || menu.hidden || index < 0) {
      setOpen(true, key === 'Home' || key === 'ArrowDown' ? items[0] : items.at(-1));
    } else {
      items[(index + (key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
    }
  });
  dropdown.addEventListener('focusout', event => {
    if (event.relatedTarget && !dropdown.contains(event.relatedTarget)) setOpen(false);
  });
  document.addEventListener('click', event => {
    if (!menu.hidden && !dropdown.contains(event.target)) setOpen(false);
  });
}
$$('[data-history-layout]').forEach(button => button.onclick = () => {
  historyLayout = button.dataset.historyLayout;
  $$('[data-history-layout]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
  renderHistory();
});
$('#history-batch').onclick = () => {
  if (historyDeleting) return;
  historyBatch = !historyBatch;
  historySelection.clear();
  renderHistory();
};
function setHistoryPageSelection(selected) {
  if (!historyBatch || historyDeleting) return;
  for (const input of historyPageSelectors()) {
    const file = input.closest('.history-tile').dataset.file;
    if (selected) historySelection.add(file);
    else historySelection.delete(file);
  }
  renderHistory();
}
$('#history-select-page').onclick = () => setHistoryPageSelection(true);
$('#history-clear-page').onclick = () => setHistoryPageSelection(false);
$('#history-delete-selected').onclick = async () => {
  if (historyDeleting) return;
  const rows = state.historyRows.filter(row => canSelectHistoryRow(row) && historySelection.has(row.file));
  if (!rows.length) return;
  const others = rows.filter(row => row.job.is_mine === false).length;
  const detail = others ? '其中 ' + others + ' 项属于其他用户。' : '';
  if (!confirm('删除选中的 ' + rows.length + ' 项作品？' + detail + '此操作不可恢复。')) return;
  historyDeleting = true;
  updateHistoryBatch();
  let failed = 0;
  for (const row of rows) {
    try { await deleteHistoryRow(row, row.job.is_mine === false); } catch { failed++; }
  }
  historyDeleting = false;
  refreshHistoryAfterDeletion();
  toast('已删除 ' + (rows.length - failed) + ' 项' + (failed ? '，' + failed + ' 项删除失败' : ''), failed ? 'warn' : 'ok');
};
function renderFavorites() {
  const box = $('#fav-grid');
  if (!state.favorites.length) { box.innerHTML = '<div class="empty">暂无收藏</div>'; return; }
  box.innerHTML = '';
  const navList = state.favorites.map(f => {
    const row = (state.historyRows || []).find(x => x.file === f.file);
    return { url: 'out/' + f.file, cap: f.job || '', ctx: row ? { job: row.job, item: row.item } : null };
  });
  state.favorites.forEach((f, fi) => {
    const d = document.createElement('div');
    d.className = 'tile';
    const isVid = /\.(webm|mp4)$/i.test(f.file);
    const thumb = outputThumbUrl(f.file);
    d.innerHTML = `<img class="nsfw-media" loading="lazy" src="${thumb}" alt="">` +
      (isVid ? '<span class="playbadge">▶</span>' : '') +
      `<button class="libdel" title="从收藏移除">×</button>` +
      `<div class="cap">${esc(f.job || '')}</div>`;
    d.onclick = () => {
      const row = (state.historyRows || []).find(x => x.file === f.file);
      openLightbox('out/' + f.file, f.job || '', row ? { job: row.job, item: row.item } : null, false, { list: navList, index: fi });
    };
    const delBtn = d.querySelector('.libdel');
    if (delBtn) delBtn.onclick = (e) => {
      e.stopPropagation();
      if (!confirm('从收藏移除？')) return;
      state.favorites = state.favorites.filter(x => x.file !== f.file);
      saveFavorites();
      renderFavorites();
      toast('已移除收藏');
    };
    box.appendChild(d);
  });
}

/* ---------- 设置 ---------- */
function setPlatform(plat) {
  state.platform = plat;
  localStorage.setItem('studio.platform', plat);
  $$('[data-plat]').forEach(b => b.classList.toggle('on', b.dataset.plat === plat));
  $('#set-autodl').hidden = plat !== 'autodl';
  $('#set-vast').hidden = plat !== 'vast';
  $('#set-save').hidden = plat === 'autodl';
  $('#set-env').hidden = plat !== 'vast';
  const st = $('#set-status');
  if (st) { st.textContent = ''; st.className = 'hint'; }
  if (plat === 'vast') loadEnvJobs();
}
$$('[data-plat]').forEach(b => b.addEventListener('click', () => { setPlatform(b.dataset.plat); loadLoras(); }));
const advPresets = {
  // 极速与快速用同一个 LoRA，只把 steps 从 4 压到 3。
  // 实测（同 prompt、同 seed、1152x1536）：4 步 14.1s / 3 步 11.6s，省 2.5 秒；
  // MAE 4.7/255、PSNR 30 dB、锐度比 1.003 —— 结构和细节不塌，只是极细纹理略简。
  // 之所以单独做一个预设而不是把快速模式改掉：低步数在少数提示词上会掉细节，
  // 想快就点它，想稳还用 4 步，选择权留给用户。
  turbo: {
    model: 'chatr',
    file: 'chatrlabs-omni-turbo-4step-fp32.safetensors',
    steps: 3,
    description: '1 积分／张。适合批量试错，极细纹理可能略简。',
  },
  fast: {
    model: 'chatr',
    file: 'chatrlabs-omni-turbo-4step-fp32.safetensors',
    description: '2 积分／张。适合试提示词、快速看效果，或先比较几种方案。',
  },
  enhanced: {
    model: 'noct',
    steps: 18,
    file: 'qwen2_1-femaledVaginus-nsfw-v1.3-fine.safetensors',
    description: '3 积分／张。适合方向确定后出成图，或进一步打磨细节。',
  },
};
const advPresetButtons = $$('[data-adv-preset]');
let loraLoadId = 0;
let loraLoading = false;

function advPresetOption(preset) {
  if (loraLoading) return null;
  return [...$('#adv-lora').options].find(option => option.value === preset.file);
}

function refreshAdvPresets() {
  const unavailable = [];
  for (const button of advPresetButtons) {
    const preset = advPresets[button.dataset.advPreset];
    const option = advPresetOption(preset);
    button.disabled = !option || option.disabled;
    if (button.disabled) unavailable.push(button.textContent.trim());
    // 极速模式复用同一个 LoRA，只能用 steps 区分它和快速模式，
    // 所以预设可以自带 steps；没写就沿用 LoRA 的默认步数。
    // option 在 LoRA 还在加载时是 null，这里必须先判空再读 dataset。
    const wantSteps = preset.steps != null ? preset.steps : (option ? option.dataset.steps : null);
    const active = !button.disabled && $('#adv-model').value === preset.model && $('#adv-lora').value === preset.file &&
      Number($('#adv-steps').value) === Number(wantSteps) &&
      Number($('#adv-strength').value) === Number(option.dataset.strength);
    button.setAttribute('aria-pressed', String(active));
    const tip = document.getElementById(button.getAttribute('aria-describedby'));
    const lines = [preset.description];
    if (button.disabled) lines.push(loraLoading ? '正在加载…' : '当前平台不可用');
    tip.textContent = lines.join('\n');
  }
  const status = $('#adv-preset-status');
  const selectedUnavailable = $('#adv-lora').selectedOptions[0]?.disabled;
  status.textContent = loraLoading ? '' :
    selectedUnavailable ? '当前 LoRA 未安装，请选择其他生成模式或 LoRA' :
    unavailable.length ? unavailable.join('、') + '在当前平台不可用' : '';
  status.hidden = !status.textContent;
  updateGenerationCreditQuote();
}

function applyAdvPreset(key) {
  const preset = advPresets[key];
  const option = advPresetOption(preset);
  if (!option || option.disabled) return false;
  $('#adv-model').value = preset.model;
  const lora = $('#adv-lora');
  lora.value = option.value;
  // change 处理器会把 strength/steps 拨回 LoRA 的默认值，所以预设的覆盖值
  // 必须写在 dispatch 之后，否则极速模式的 3 步会被立刻改回 4 步。
  lora.dispatchEvent(new Event('change'));
  if (preset.steps != null) $('#adv-steps').value = String(preset.steps);
  if (preset.strength != null) $('#adv-strength').value = String(preset.strength);
  fmtAdvStrength();
  refreshAdvPresets();
  saveAdvPrefs();
  return true;
}

for (const button of advPresetButtons) {
  button.addEventListener('click', () => applyAdvPreset(button.dataset.advPreset));
  const control = button.parentElement;
  const resetTip = () => { delete control.dataset.tipDismissed; };
  control.addEventListener('pointerenter', resetTip);
  button.addEventListener('focus', resetTip);
}
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  for (const button of advPresetButtons) {
    const control = button.parentElement;
    if (control.matches(':hover') || button.matches(':focus-visible')) control.dataset.tipDismissed = '';
  }
});

function fmtAdvStrength() { $('#adv-strength-val').textContent = Number($('#adv-strength').value).toFixed(2); }
function saveAdvPrefs() {
  refreshAdvPresets();
  try {
    localStorage.setItem('studio.lora', $('#adv-lora').value);
    localStorage.setItem('studio.loraStrength', $('#adv-strength').value);
    localStorage.setItem('studio.steps', $('#adv-steps').value);
    localStorage.setItem('studio.model', $('#adv-model').value);
  } catch (e) { /* 忽略 */ }
}
let loraLoadRequest = null;
const defaultModePresets = { edit: 'turbo', faceswap: 'turbo', compose: 'enhanced', smart_pose: 'turbo' };
let pendingModePreset = null;

function applyDefaultModePreset() {
  if (!pendingModePreset || loraLoading || !loraLoadRequest) return;
  const preset = pendingModePreset;
  pendingModePreset = null;
  applyAdvPreset(preset);
}
function loadLoras() {
  loraLoadRequest = loadLoraOptions();
  return loraLoadRequest;
}

function updateLoraOptionAvailability(option, available) {
  option.disabled = !available;
  option.textContent = option.dataset.label + (available ? '' : ' · 未安装');
}

async function refreshLoraAvailability(query, loadId) {
  try {
    for (const delay of [1200, 2000, 3500, 6500]) {
      await new Promise(resolve => setTimeout(resolve, delay));
      if (loadId !== loraLoadId) return;
      const result = await api('api/loras?' + query);
      if (loadId !== loraLoadId) return;
      if (result.refresh_pending) continue;
      if (result.available_known) {
        const availability = new Map(result.loras.map(lora => [lora.file, lora.available]));
        for (const option of $('#adv-lora').options) {
          if (availability.has(option.value)) updateLoraOptionAvailability(option, availability.get(option.value));
        }
        refreshAdvPresets();
      }
      return;
    }
  } catch (e) { /* 保留当前选项，等待下次刷新 */ }
}

async function loadLoraOptions() {
  const sel = $('#adv-lora');
  const loadId = ++loraLoadId;
  loraLoading = true;
  refreshAdvPresets();
  try {
    const qs = new URLSearchParams({ platform: state.platform });
    if (state.platform === 'vast') {
      const iid = localStorage.getItem('studio.instance');
      if (iid) qs.set('instance_id', iid);
    }
    const r = await api('api/loras?' + qs.toString());
    if (loadId !== loraLoadId) return;
    sel.innerHTML = '';
    state.loraLabels = {};
    const catalog = r.loras || [];
    catalog.forEach(l => {
      state.loraLabels[l.file] = l.label;
      if (l.manual === false) return;
      const o = document.createElement('option');
      o.value = l.file;
      o.dataset.strength = l.strength;
      o.dataset.steps = l.steps;
      o.dataset.model = l.model || '';
      const name = l.label.replace(/\s*(?:（[^（）]*）|\([^()]*\))\s*$/, '')
        .replace(/^(ChatR Turbo)\s*4\s*步$/, '$1');
      o.dataset.label = name || l.label;
      updateLoraOptionAvailability(o, l.available);
      sel.appendChild(o);
    });
    const saved = localStorage.getItem('studio.lora');
    let pick = [...sel.options].find(o => o.value === saved && !o.disabled);
    if (!pick && catalog.some(l => l.file === saved && l.manual === false)) {
      const preset = $('#adv-model').value === 'chatr' ? advPresets.fast : advPresets.enhanced;
      pick = [...sel.options].find(o => o.value === preset.file && !o.disabled);
      if (pick) {
        $('#adv-steps').value = pick.dataset.steps;
        $('#adv-strength').value = pick.dataset.strength;
        fmtAdvStrength();
      }
    }
    if (!pick) pick = [...sel.options].find(o => !o.disabled);
    if (pick) sel.value = pick.value;
    syncModelLora('model');
    if (r.refresh_pending) refreshLoraAvailability(qs.toString(), loadId);
  } catch (e) {
    if (loadId === loraLoadId) sel.innerHTML = '<option value="">默认 LoRA</option>';
  } finally {
    if (loadId === loraLoadId) {
      loraLoading = false;
      applyDefaultModePreset();
      refreshAdvPresets();
    }
  }
}
function syncModelLora(changed) {
  const loraSel = $('#adv-lora');
  const modelSel = $('#adv-model');
  const opt = loraSel.selectedOptions[0];
  if (!opt) return;
  const need = opt.dataset.model || '';
  if (need && modelSel.value !== need) {
    if (changed === 'lora') {
      modelSel.value = need;
      toast('已切换底模：' + modelSel.selectedOptions[0].textContent);
    } else {
      const fallback = [...loraSel.options].find(o2 => !o2.disabled && o2.value !== 'none' &&
        (!o2.dataset.model || o2.dataset.model === modelSel.value));
      if (fallback) {
        loraSel.value = fallback.value;
        if (fallback.dataset.strength) $('#adv-strength').value = fallback.dataset.strength;
        if (fallback.dataset.steps) $('#adv-steps').value = fallback.dataset.steps;
        fmtAdvStrength();
        toast('已切回普通 LoRA');
      }
    }
  }
  saveAdvPrefs();
}
$('#adv-lora').addEventListener('change', () => {
  const o = $('#adv-lora').selectedOptions[0];
  if (o && o.dataset.strength) $('#adv-strength').value = o.dataset.strength;
  if (o && o.dataset.steps) $('#adv-steps').value = o.dataset.steps;
  fmtAdvStrength();
  syncModelLora('lora');
});
$('#adv-strength').addEventListener('input', () => { fmtAdvStrength(); saveAdvPrefs(); });
$('#adv-steps').addEventListener('change', saveAdvPrefs);
$('#adv-model').addEventListener('change', () => syncModelLora('model'));
(function initAdvPrefs() {
  try {
    const s = localStorage.getItem('studio.loraStrength');
    if (s) $('#adv-strength').value = s;
    const st = localStorage.getItem('studio.steps');
    if (st) $('#adv-steps').value = st;
    const m = localStorage.getItem('studio.model');
    if (m && [...$('#adv-model').options].some(o => o.value === m)) $('#adv-model').value = m;
  } catch (e) { /* 忽略 */ }
  fmtAdvStrength();
})();
function profileStorageKey() {
  return 'studio.profile.' + (currentUser ? currentUser.id : 'anon');
}
// 用户对外 ID 从数字换成了 6 位随机码，localStorage 命名空间也跟着变。
// 只在「该前缀下恰好只有一个旧数字命名空间」时才搬运：同一浏览器登过多个账号时
// 无法判断哪串数字属于当前用户，宁可不动，也不能把别人的收藏搬过来。
function legacyScopedKeys(prefix) {
  const out = [];
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith(prefix) && /^\d+$/.test(key.slice(prefix.length))) out.push(key);
    }
  } catch (e) { /* 忽略 */ }
  return out;
}
function readScopedRaw(prefix) {
  const key = prefix + (currentUser ? currentUser.id : 'anon');
  let raw = null;
  try { raw = localStorage.getItem(key); } catch (e) { raw = null; }
  if (raw !== null) return raw;
  const legacy = legacyScopedKeys(prefix);
  if (legacy.length === 1) {
    try {
      const old = localStorage.getItem(legacy[0]);
      if (old !== null) { localStorage.setItem(key, old); return old; }
    } catch (e) { /* 忽略 */ }
  }
  return null;
}
function readLocalProfile() {
  try { return JSON.parse(readScopedRaw('studio.profile.') || '{}') || {}; } catch (e) { return {}; }
}
function shortAccountName(user) {
  if (!user) return '';
  const dn = String(user.display_name || '').trim();
  if (dn && !dn.includes('@')) return dn;
  return String(user.email || dn || '用户').split('@')[0];
}
function applyAvatarView(el, avatarUrl, fallbackText) {
  if (!el) return;
  if (avatarUrl) {
    el.textContent = '';
    el.style.backgroundImage = `url(${JSON.stringify(avatarUrl)})`;
  } else {
    el.style.backgroundImage = '';
    el.textContent = fallbackText;
  }
}
function loadProfile() {
  const profile = readLocalProfile();
  const loggedIn = Boolean(currentUser);
  const shortName = loggedIn ? shortAccountName(currentUser) : '';
  const nickname = String(profile.nickname || (loggedIn ? shortName : ''));
  if (!$('#profile-fields').open) $('#profile-nickname').value = nickname;
  $('#profile-username').value = loggedIn ? (currentUser.display_name || shortName) : (profile.username || '本机用户');
  $('#profile-email').value = loggedIn ? (currentUser.email || '') : (profile.email || '');
  $('#profile-email').placeholder = ($('#profile-email').value) ? '' : '未绑定';
  $('#profile-overview-name').textContent = nickname || shortName || '账户资料';
  $('#profile-overview-email').textContent = loggedIn ? currentUser.email : '';
  const role = $('#profile-overview-role');
  const roleText = currentUser?.role === 'admin' ? '管理员' : currentUser?.is_member ? 'VIP' : '';
  role.hidden = !roleText;
  role.textContent = roleText;
  $('#profile-password-shortcut').disabled = !loggedIn;
  const fallbackChar = (nickname || shortName || '未').slice(0, 1).toUpperCase();
  applyAvatarView($('#profile-avatar'), profile.avatar, fallbackChar);
  const statusText = !loggedIn ? '未登录'
    : currentUser.status === 'active' ? '已登录'
    : currentUser.status === 'pending' ? '待验证邮箱' : '已封禁';
  $('#profile-user-id').textContent = loggedIn
    ? `#${currentUser.id}${currentUser.role === 'admin' ? ' · 管理员' : ''}`
    : '—';
  $('#profile-user-id').hidden = !loggedIn;
  $('#profile-status').textContent = statusText;
  const chpwdBtn = $('#profile-change-password');
  if (chpwdBtn) chpwdBtn.disabled = !loggedIn;
  const chpwdText = $('#profile-password-text');
  if (chpwdText) chpwdText.textContent = loggedIn ? '点击修改' : '登录后可用';
  const logoutBtn = $('#profile-logout');
  if (logoutBtn) logoutBtn.disabled = !loggedIn;
  const sessionsBtn = $('#profile-sessions');
  if (sessionsBtn) sessionsBtn.disabled = !loggedIn;
  const sessionsText = $('#profile-sessions-text');
  if (sessionsText) sessionsText.textContent = loggedIn ? '查看与踢下线' : '登录后可用';
  const logoutText = $('#profile-logout-text');
  if (logoutText) logoutText.textContent = loggedIn ? currentUser.email : '未登录';
  const delBtn = $('#profile-delete-account');
  if (delBtn) delBtn.disabled = !loggedIn;
  const delText = $('#profile-delete-text');
  if (delText) delText.textContent = loggedIn ? '不可恢复' : '登录后可用';
  renderCreditCenter();
  renderMemberRows();
}
function renderMemberRows() {
  const member = isMember();
  const adultBtn = $('#profile-adult');
  if (!adultBtn) return;
  const adultOn = member && adultAccessAllowed() && adultUnlocked;
  adultBtn.disabled = !currentUser;
  if (member) adultBtn.removeAttribute('aria-haspopup');
  else adultBtn.setAttribute('aria-haspopup', 'dialog');
  adultBtn.setAttribute('aria-checked', String(adultOn));
  $('#profile-adult-text').textContent = adultOn ? '开' : '关';
  renderMemberApply();
  renderInviteRow();
}
function renderMemberApply() {
  const banner = $('#profile-member-banner');
  const btn = $('#profile-member-apply');
  if (!banner || !btn) return;
  const loggedIn = Boolean(currentUser);
  const member = isMember();
  $('#membership-showcase').dataset.member = String(member);
  $('#profile-member-title').textContent = member ? 'ArtCat 普通会员' : '普通会员权益';
  $('#profile-member-state').hidden = !member;
  banner.hidden = !loggedIn;
  btn.disabled = false;
  btn.textContent = member ? '查看会员权益' : '查看权益详情';
  renderHudMember();
}
function focusMemberApplication() {
  const banner = $('#profile-member-banner');
  if (!banner || banner.hidden) return;
  banner.scrollIntoView({ block: 'nearest' });
  const applyButton = $('#profile-member-apply');
  if (applyButton && !applyButton.disabled) applyButton.focus({ preventScroll: true });
}
function renderHudMember() {
  const loggedIn = Boolean(currentUser);
  const member = isMember();
  $('#hud-vip').hidden = !member;
  $('#account-member-status').textContent = currentUser?.role === 'admin' ? '管理员' : member ? '普通会员' : '普通用户';
  const card = $('#sidebar-member-card');
  card.hidden = !loggedIn;
  card.dataset.member = String(member);
  $('#sidebar-member-caption').textContent = member ? '当前已开通' : '一次性开通';
  $('#sidebar-member-price').hidden = member;
  $('#sidebar-member-action').textContent = member ? '查看会员权益' : '了解会员权益';
  $('#sidebar-member-open').title = '查看普通会员权益';
  $('#sidebar-member-open').setAttribute('aria-label', $('#sidebar-member-open').title);
}
// 兑换码仅用于赠送积分；账号通过邮箱验证激活。
function renderInviteRow() {
  const btn = $('#profile-invite');
  if (!btn) return;
  const loggedIn = Boolean(currentUser);
  btn.disabled = !loggedIn;
  $('#profile-invite-code').disabled = !loggedIn;
  const text = $('#profile-invite-text');
  const hint = $('#profile-invite-hint');
  const pending = loggedIn && currentUser.status === 'pending';
  if (text) {
    text.textContent = '立即兑换';
  }
  if (hint) {
    hint.textContent = !loggedIn ? '登录后可输入兑换码。'
      : pending ? '请先验证邮箱激活账号，再兑换赠送积分。'
      : '领取兑换码赠送积分前需验证邮箱。每个兑换码可使用一次。';
  }
}
function loadPrefs() {
  const ratio = localStorage.getItem('studio.draft.ratio') || 'original';
  const count = localStorage.getItem('studio.draft.count') || '1';
  const videoSize = localStorage.getItem('studio.draft.videoSize') || '448p';
  $('#pref-ratio').value = [...$('#pref-ratio').options].some(o => o.value === ratio) ? ratio : 'original';
  $('#pref-count').value = [...$('#pref-count').options].some(o => o.value === count) ? count : '1';
  $('#pref-video-size').value = [...$('#pref-video-size').options].some(o => o.value === videoSize) ? videoSize : '448p';
  if (adultUnlocked && !adultAccessAllowed()) {
    adultUnlocked = false;
    applyAdultGate();
    renderMemberRows();
  }
}
async function loadUsage() {
  try {
    const jobs = await fetchJobs();
    const ym = new Date().toISOString().slice(0, 7);
    let images = 0, videos = 0;
    for (const job of jobs) {
      if (!String(job.created || '').startsWith(ym)) continue;
      for (const item of job.items || []) {
        if (item.status !== 'done' || !item.file) continue;
        if (/\.(webm|mp4)$/i.test(item.file)) videos++; else images++;
      }
    }
    $('#usage-images').textContent = images;
    $('#usage-videos').textContent = videos;
    const [portraits, poses, costumes, prompts, storage] = await Promise.all([
      api('api/ref_portraits'), api('api/ref_poses'), api('api/ref_costumes'), api('api/prompts'),
      api('api/storage/me').catch(() => null),
    ]);
    const materials = (portraits.portraits || []).length + (poses.poses || []).length
      + (costumes.costumes || []).length + (costumes.outfits || []).length;
    const promptCount = (prompts.prompts || []).length;
    $('#usage-materials').textContent = materials;
    $('#usage-prompts').textContent = promptCount;
    const values = { images, videos, materials, prompts: promptCount };
    const max = Math.max(1, ...Object.values(values));
    for (const [key, value] of Object.entries(values)) {
      const bar = $('#usage-' + key + '-bar');
      if (bar) bar.style.width = Math.round(value / max * 100) + '%';
    }
    if (storage && $('#usage-storage')) {
      const usedMb = (storage.used_bytes || 0) / (1024 * 1024);
      $('#usage-storage').textContent = usedMb >= 1024 ? (usedMb / 1024).toFixed(2) + ' GB' : Math.round(usedMb) + ' MB';
      $('#usage-storage-limit').textContent = storage.quota_mb > 0 ? `/ ${(storage.quota_mb / 1024).toFixed(storage.quota_mb % 1024 === 0 ? 0 : 1)} GB` : '不限';
      const sbar = $('#usage-storage-bar');
      if (sbar) sbar.style.width = (storage.quota_mb > 0 ? Math.min(100, storage.percent || 0) : 12) + '%';
    }
  } catch (e) { /* 保留占位 */ }
}
function loadSettings(includeUsage = true) {
  setPlatform(state.platform);
  loadLoras();
  loadProfile();
  loadPrefs();
  if (includeUsage) loadUsage();
  const iid = localStorage.getItem('studio.instance');
  if (iid) $('#set-instance').value = iid;
}
const profileDialog = $('#profile-fields');
$('#edit-profile-form').addEventListener('submit', event => {
  event.preventDefault();
  const nickname = $('#profile-nickname').value.trim().slice(0, 40);
  const profile = readLocalProfile();
  profile.nickname = nickname;
  try {
    localStorage.setItem(profileStorageKey(), JSON.stringify(profile));
    loadProfile();
    renderAccount();
    profileDialog.close();
    toast('个人资料已保存');
  } catch (e) { $('#profile-edit-error').textContent = '保存失败，请稍后重试。'; }
});
$('#profile-edit').addEventListener('click', () => {
  if (!currentUser) return showAuthGate();
  $('#profile-edit-error').textContent = '';
  $('#profile-nickname').value = $('#profile-overview-name').textContent;
  profileDialog.showModal();
  $('#profile-nickname').focus();
});
$('#profile-password-shortcut').addEventListener('click', () => $('#profile-change-password').click());
$('#profile-avatar-pick').addEventListener('click', () => $('#profile-avatar-file').click());
$('#profile-avatar-file').addEventListener('change', () => {
  const file = $('#profile-avatar-file').files[0];
  if (!file) return;
  const img = new Image();
  const url = URL.createObjectURL(file);
  img.onload = () => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 128;
    const ctx = canvas.getContext('2d');
    const side = Math.min(img.width, img.height);
    ctx.drawImage(img, (img.width - side) / 2, (img.height - side) / 2, side, side, 0, 0, 128, 128);
    const profile = readLocalProfile();
    profile.avatar = canvas.toDataURL('image/webp', 0.82);
    try {
      localStorage.setItem(profileStorageKey(), JSON.stringify(profile));
      loadProfile();
      renderAccount();
      toast('头像已更新');
    } catch (e) { toast('头像保存失败：' + e.message); }
    URL.revokeObjectURL(url);
  };
  img.onerror = () => { URL.revokeObjectURL(url); toast('无法读取这张图片'); };
  img.src = url;
  $('#profile-avatar-file').value = '';
});
$('#pref-ratio').addEventListener('change', e => {
  try { localStorage.setItem('studio.draft.ratio', e.target.value); } catch (err) { /* 忽略 */ }
  $('#ratio').value = e.target.value;
  toast('默认图片比例已更新');
});
$('#pref-count').addEventListener('change', e => {
  try { localStorage.setItem('studio.draft.count', e.target.value); } catch (err) { /* 忽略 */ }
  $('#count').value = e.target.value;
  updateGenerationCreditQuote();
  toast('默认生成数量已更新');
});
$('#pref-video-size').addEventListener('change', e => {
  try { localStorage.setItem('studio.draft.videoSize', e.target.value); } catch (err) { /* 忽略 */ }
  $('#i2v-size').value = e.target.value;
  toast('默认视频分辨率已更新');
});
$('#hud-mask').addEventListener('click', toggleNsfw);
$('#set-save').addEventListener('click', async () => {
  try {
    localStorage.setItem('studio.instance', $('#set-instance').value.trim());
    loadLoras();
    toast('已保存');
  } catch (e) { toast('保存失败：' + e.message); }
});
$('#set-check').addEventListener('click', async () => {
  const el = $('#set-status');
  try {
    if (state.platform === 'vast') {
      const id = $('#set-instance').value.trim();
      if (!id) { el.textContent = '请先填 Vast 实例 ID'; el.className = 'hint warn'; return; }
      el.textContent = '检查中…'; el.className = 'hint';
      const s = await api('api/vast/status?instance_id=' + encodeURIComponent(id));
      const gpu = s.gpu ? ` · ${s.gpu}` : '';
      if (s.ssh) el.textContent = (s.comfy ? 'SSH 正常 · ComfyUI 已就绪' : 'SSH 正常 · ComfyUI 未启动') + gpu;
      else if (s.status && s.status !== 'running') el.textContent = `实例状态：${s.status}` + gpu;
      else el.textContent = '连接失败' + (s.error ? `：${s.error}` : '') + gpu;
      el.className = 'hint ' + (s.ssh ? 'ok' : 'warn');
      return;
    }
    const s = await api('api/autodl/status');
    el.textContent = s.ssh ? (s.comfy ? 'SSH 正常 · ComfyUI 已就绪' : 'SSH 正常 · ComfyUI 未启动') : `连接失败：${s.host}:${s.port}`;
    el.className = 'hint ' + (s.ssh ? 'ok' : 'warn');
  } catch (e) { el.textContent = '检查失败：' + e.message; el.className = 'hint warn'; }
});

/* ---------- Vast 环境配置 ---------- */
let envPolling = null;
async function startEnv() {
  const instance = $('#set-instance').value.trim();
  if (!instance) { $('#env-status').textContent = '请先填实例 ID'; return; }
  localStorage.setItem('studio.instance', instance);
  $('#set-env-go').disabled = true;
  $('#env-status').textContent = '提交中…';
  try {
    const r = await api('api/env/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ instance_id: instance, conn_id: '47289' }),
    });
    $('#env-log').hidden = false;
    $('#env-log').textContent = '';
    $('#env-bar').hidden = false;
    $('#env-bar i').style.width = '5%';
    loadEnvJobs();
    pollEnv(r.job_id);
  } catch (e) {
    $('#env-status').textContent = '失败：' + e.message;
    $('#set-env-go').disabled = false;
  }
}
function pollEnv(id) {
  if (envPolling === id) return;
  envPolling = id;
  const tick = async () => {
    try {
      const j = await api('api/env/jobs/' + id);
      const pct = j.status === 'done' ? 100 : (j.phase === '开机安装' ? 40 : 5);
      $('#env-bar i').style.width = pct + '%';
      $('#env-status').textContent = `${j.phase || j.status}` + (j.error ? ' · ' + j.error : '');
      const log = $('#env-log');
      log.textContent = (j.log || []).join('\n');
      log.scrollTop = log.scrollHeight;
      if (['done', 'failed', 'stopped', 'interrupted'].includes(j.status)) {
        envPolling = null;
        $('#set-env-go').disabled = false;
        setTimeout(loadEnvJobs, 800);
        return;
      }
    } catch (e) { /* 下轮重试 */ }
    setTimeout(tick, 3000);
  };
  tick();
}
function renderEnvList(list) {
  const box = $('#env-list');
  if (!box) return;
  box.innerHTML = '';
  list.filter(j => ['queued', 'running', 'done', 'failed'].includes(j.status)).slice(0, 5).forEach(j => {
    const row = document.createElement('div');
    row.className = 'env-row';
    const s = document.createElement('span');
    s.textContent = `${j.id} · ${j.instance} · ${j.status}${j.phase ? ' · ' + j.phase : ''}`;
    row.appendChild(s);
    if (['queued', 'running'].includes(j.status)) {
      const b = document.createElement('button');
      b.className = 'mini danger';
      b.textContent = '停止';
      b.onclick = async () => {
        b.disabled = true;
        try { await api(`api/env/jobs/${j.id}/stop`, { method: 'POST' }); } catch (e) { /* 忽略 */ }
        loadEnvJobs();
      };
      row.appendChild(b);
    }
    box.appendChild(row);
  });
}
async function loadEnvJobs() {
  if (state.platform !== 'vast') return;
  try {
    const list = await api('api/env/jobs');
    renderEnvList(list);
    const active = list.find(j => ['queued', 'running'].includes(j.status));
    if (active) {
      $('#env-log').hidden = false;
      $('#env-bar').hidden = false;
      $('#set-env-go').disabled = true;
      $('#env-status').textContent = `${active.phase || active.status}（${active.instance}）`;
      pollEnv(active.id);
    } else {
      $('#set-env-go').disabled = false;
    }
  } catch (e) { /* 忽略 */ }
}
async function checkEnv() {
  const id = $('#set-instance').value.trim();
  if (!id) { $('#env-status').textContent = '请先填实例 ID'; return; }
  $('#set-env-check').disabled = true;
  $('#env-status').textContent = '检查中…';
  try {
    const r = await api('api/env/inspect/' + encodeURIComponent(id));
    const box = $('#env-list');
    box.innerHTML = '';
    if (r.error) { $('#env-status').textContent = r.error; return; }
    $('#env-status').textContent = r.note || (r.ready ? '✅ 环境完整，无需重装' : '⚠️ 环境不完整，可以点「配置环境」补齐');
    (r.items || []).forEach(it => {
      const row = document.createElement('div');
      row.className = 'env-row';
      const l = document.createElement('span');
      l.textContent = `${it.ok ? '✅' : '❌'} ${it.name}`;
      const d = document.createElement('span');
      d.textContent = it.detail || '';
      row.append(l, d);
      box.appendChild(row);
    });
  } catch (e) {
    $('#env-status').textContent = '检查失败：' + e.message;
  } finally {
    $('#set-env-check').disabled = false;
  }
}
$('#set-env-check').addEventListener('click', checkEnv);
$('#set-env-go').addEventListener('click', startEnv);


/* ---------- 用户与管理员 ---------- */


function renderCreditCenter() {
  for (const item of $$('.profile-rates [data-credit-rate]')) {
    item.textContent = generationCreditRates[item.dataset.creditRate];
  }
  const credits = currentUser ? currentUser.credits.toLocaleString('zh-CN') : '—';
  $('#profile-credits').textContent = credits;
  $('#profile-overview-credits').textContent = credits;
  $$('[data-credit-buy]').forEach(button => { button.disabled = !nowpayEnabled || currentUser?.status !== 'active'; });
  $$('[data-credit-history]').forEach(button => { button.disabled = !currentUser; });
}

const creditHistoryReasons = {
  nowpay_points: '支付宝充值到账', job_reserve: '生成扣费', job_refund: '生成积分退回',
  invite_register: '兑换码赠送', invite_redeem: '兑换码赠送', admin: '积分调整',
  email_verify_bonus: '邮箱验证开通赠送',
};
const creditHistoryDate = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
let creditHistoryView = null;

async function loadCreditHistory(view) {
  if (view.loading) return;
  view.loading = true;
  const status = $('#credit-history-status');
  const more = $('#credit-history-more');
  const list = $('#credit-history-list');
  const query = new URLSearchParams({ kind: view.kind });
  if (view.before !== null) query.set('before', view.before);
  more.disabled = true;
  status.textContent = '正在查询…';
  try {
    const { entries, next_before } = await api('api/account/credits?' + query);
    if (creditHistoryView !== view) return;
    for (const entry of entries) {
      const row = document.createElement('li');
      const info = document.createElement('div');
      const reason = document.createElement('b');
      const date = document.createElement('time');
      const change = document.createElement('div');
      const delta = document.createElement('b');
      const balance = document.createElement('span');
      reason.textContent = creditHistoryReasons[entry.reason] || '积分变动';
      const timestamp = new Date(entry.created_at);
      date.dateTime = entry.created_at;
      date.textContent = Number.isFinite(timestamp.getTime()) ? creditHistoryDate.format(timestamp) : '时间未知';
      delta.textContent = (entry.delta > 0 ? '+' : '') + entry.delta.toLocaleString('zh-CN') + ' 积分';
      delta.classList.toggle('credit-added', entry.delta > 0);
      balance.textContent = '余额 ' + entry.balance_after.toLocaleString('zh-CN');
      info.append(reason, date);
      change.append(delta, balance);
      row.append(info, change);
      list.append(row);
    }
    view.before = next_before;
    more.textContent = '加载更多';
    more.hidden = next_before === null;
    status.textContent = list.childElementCount ? '' : view.kind === 'recharge' ? '暂无充值到账记录' : '暂无积分记录';
  } catch (error) {
    if (creditHistoryView !== view) return;
    status.textContent = error.message;
    more.textContent = '重试';
    more.hidden = false;
  } finally {
    view.loading = false;
    if (creditHistoryView === view) more.disabled = false;
  }
}

$$('[data-credit-history]').forEach(button => button.addEventListener('click', () => {
  const view = { kind: button.dataset.creditHistory, before: null, loading: false };
  creditHistoryView = view;
  $('#credit-history-title').textContent = view.kind === 'recharge' ? '充值记录' : '积分明细';
  $('#credit-history-list').replaceChildren();
  $('#credit-history-more').hidden = true;
  $('#credit-history-dialog').showModal();
  loadCreditHistory(view);
}));
$('#credit-history-dialog').addEventListener('close', event => {
  if (!event.currentTarget.open) creditHistoryView = null;
});
$('#credit-history-more').addEventListener('click', () => { if (creditHistoryView) loadCreditHistory(creditHistoryView); });
$$('[data-credit-buy]').forEach(button => button.addEventListener('click', openNowPay));

function updateNowPayControls() {
  $('#nowpay-open').hidden = !nowpayEnabled;
  $('#nowpay-use-label').textContent = nowpayPoints ? '生图优先使用旧余额' : '使用生图次数';
  $('#nowpay-controls').hidden = !nowpayEnabled || !nowpayLegacyAvailable;
  if ($('#nowpay-controls').hidden) $('#nowpay-use').checked = false;
  renderCreditCenter();
  updateGenerationCreditQuote();
}
$('#nowpay-use').addEventListener('change', updateGenerationCreditQuote);

const nowpayPurchases = new Map();
let nowpayLoading = false;
let nowpayCreatingPurchase = false;

function setNowPayBalance(value, note = '') {
  $('#nowpay-balance-value').textContent = value ?? '—';
  $('#nowpay-balance-note').textContent = note;
  $('#nowpay-balance-note').hidden = !note;
}

let nowpayCatalogRequest;

function getNowPayCatalog() {
  nowpayCatalogRequest ||= api('api/nowpay/catalog').finally(() => { nowpayCatalogRequest = null; });
  return nowpayCatalogRequest;
}

async function refreshNowPayBalance() {
    const result = await api('api/nowpay?balance_only=1');
    const local = result.available_locally || 0;
    const points = result.unit === 'POINT';
    let balanceStatus = '';
    if (points) {
      let credits = result.credits;
      if (!result.requires_email_verification) {
        try {
          const claim = await api('api/nowpay/claim-points', { method: 'POST' });
          credits = claim.credits;
          if (claim.added > 0) balanceStatus = `已到账 ${claim.added} 积分。`;
        } catch (error) { balanceStatus = error.message; }
      }
      if (currentUser) {
        currentUser.credits = credits;
        $('#account-credits').textContent = String(credits);
        renderCreditCenter();
      }
      const legacy = local + (result.legacy_remaining || 0);
      if (result.legacy_remaining !== null || local > 0) nowpayLegacyAvailable = legacy > 0;
      updateNowPayControls();
      setNowPayBalance(credits, legacy > 0 ? `旧生图次数 ${legacy} 次` : '');
    } else {
      setNowPayBalance(result.remaining === null ? (local || null) : result.remaining + local,
        result.remaining === null ? '暂未查到支付宝余额' : '');
    }
    return balanceStatus;
}

function showRechargeVerification(required) {
  const panel = $('#nowpay-verification');
  panel.hidden = !required;
  if (!required) {
    $('#nowpay-email-feedback').hidden = true;
    return;
  }
  $('#nowpay-verify-address').textContent = currentUser?.email || '请先确认当前账号的邮箱地址。';
  $('#nowpay-checkout').hidden = true;
}

async function refreshNowPay() {
  if (nowpayLoading || nowpayCreatingPurchase) return;
  nowpayLoading = true;
  const status = $('#nowpay-status');
  const selected = $('#nowpay-options input:checked')?.value;
  $('#nowpay-packages').disabled = true;
  $('#nowpay-buy').disabled = true;
  $('#nowpay-refresh').disabled = true;
  status.textContent = '正在查询充值档位…';
  const balance = refreshNowPayBalance();
  const catalog = getNowPayCatalog().then(result => {
    const points = result.unit === 'POINT';
    $('#nowpay-options').replaceChildren();
    const chosen = result.options.some(option => option.sku_id === selected) ? selected : result.options[0]?.sku_id;
    for (const option of result.options) {
      const label = document.createElement('label');
      const radio = document.createElement('input');
      const name = document.createElement('span');
      const price = document.createElement('span');
      label.className = 'nowpay-pack';
      radio.type = 'radio';
      radio.name = 'nowpay-pack';
      radio.value = option.sku_id;
      radio.checked = chosen === option.sku_id;
      name.className = 'nowpay-pack-name';
      name.textContent = `${option.display_name ? option.display_name + ' · ' : ''}${option.quota_amount} ${points ? '积分' : '次'}`;
      price.className = 'nowpay-pack-price';
      price.textContent = `¥${option.price}`;
      label.append(radio, name, price);
      $('#nowpay-options').append(label);
    }
    $('#nowpay-packages').disabled = result.requires_email_verification;
    $('#nowpay-buy').disabled = result.requires_email_verification || !chosen;
    showRechargeVerification(result.requires_email_verification);
    status.textContent = result.requires_email_verification ? '' :
      result.catalog_stale ? '暂时显示上次确认的档位，购买时会重新校验。' :
      result.options.length ? '' : '暂无可购买的档位。';
  }).catch(error => { status.textContent = error.message; });
  try {
    const [wallet] = await Promise.allSettled([balance, catalog]);
    if (!status.textContent && !nowpayCreatingPurchase && $('#nowpay-checkout').hidden) {
      status.textContent = wallet.status === 'fulfilled' ? wallet.value : '余额暂未刷新，请稍后重试。';
    }
  } finally {
    nowpayLoading = false;
    $('#nowpay-refresh').disabled = nowpayCreatingPurchase;
  }
}

function openNowPay() {
  if (!nowpayEnabled) return;
  $('#nowpay-title').textContent = nowpayPoints ? 'ArtCat 积分充值' : 'ArtCat 生图次数包';
  $('#nowpay-desc-count').hidden = nowpayPoints;
  $('#nowpay-rates').hidden = !nowpayPoints;
  for (const item of $$('#nowpay-rates [data-credit-rate]')) {
    item.textContent = generationCreditRates[item.dataset.creditRate];
  }
  const dialog = $('#nowpay-dialog');
  if (!dialog.open) {
    showRechargeVerification(currentUser?.email_verified === false);
    $('#nowpay-balance-label').textContent = nowpayPoints ? '可用积分' : '可用次数';
    $('#nowpay-balance-unit').textContent = nowpayPoints ? '积分' : '次';
    setNowPayBalance(nowpayPoints ? currentUser?.credits : null);
    dialog.showModal();
  }
  refreshNowPay();
}

async function createNowPayPurchase(skuId) {
  if (nowpayCreatingPurchase || $('#nowpay-buy').disabled) return;
  nowpayCreatingPurchase = true;
  const packages = $('#nowpay-packages');
  const status = $('#nowpay-status');
  packages.disabled = true;
  $('#nowpay-buy').disabled = true;
  $('#nowpay-refresh').disabled = true;
  $('#nowpay-checkout').hidden = true;
  status.textContent = '正在创建支付宝购买链接…';
  let emailRequired = false;
  try {
    if (!nowpayPurchases.has(skuId)) {
      nowpayPurchases.set(skuId, crypto.randomUUID().replaceAll('-', ''));
    }
    const result = await api('api/nowpay/purchase', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sku_id: skuId, request_id: nowpayPurchases.get(skuId) }),
    });
    nowpayPurchases.delete(skuId);
    const mobile = navigator.userAgentData?.mobile || /Android|iPhone|iPad|iPod/i.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const appLink = $('#nowpay-app-link');
    const scanLabel = $('#nowpay-scan-label');
    appLink.hidden = !mobile;
    if (mobile) appLink.href = result.purchase_url;
    else appLink.removeAttribute('href');
    scanLabel.textContent = '支付宝扫码付款';
    scanLabel.hidden = mobile;
    $('#nowpay-qr').hidden = false;
    $('#nowpay-qr').src = result.purchase_qr_code;
    $('#nowpay-expiry').hidden = !mobile;
    $('#nowpay-expiry').textContent = result.expire_time ? `二维码有效至 ${result.expire_time}（北京时间）` : '';
    $('#nowpay-checkout').hidden = false;
    status.textContent = '付款后返回此页，点击刷新余额。';
  } catch (error) {
    if (error.code === 'NOW_PAY_PURCHASE_LINK_INVALID') nowpayPurchases.delete(skuId);
    emailRequired = error.code === 'email_unverified';
    if (emailRequired) {
      showRechargeVerification(true);
      $('#nowpay-verify-email').focus();
    }
    status.textContent = error.message;
  } finally {
    nowpayCreatingPurchase = false;
    $('#nowpay-refresh').disabled = nowpayLoading;
    packages.disabled = emailRequired;
    $('#nowpay-buy').disabled = emailRequired;
  }
}

async function initNowPay() {
  try {
    const config = await api('api/nowpay/config');
    nowpayEnabled = config.enabled;
    nowpayPoints = config.unit === 'POINT';
    nowpayLegacyAvailable = !nowpayPoints && config.legacy_enabled;
    updateNowPayControls();
    if (nowpayEnabled) getNowPayCatalog().catch(() => {});
    const url = new URL(location.href);
    if (nowpayEnabled && url.searchParams.get('nowpay') === 'return') {
      url.searchParams.delete('nowpay');
      history.replaceState(history.state, '', url);
      openNowPay();
    }
  } catch {
    nowpayEnabled = false;
    updateNowPayControls();
  }
}

let verificationUntil = 0;
let verificationHourly = false;
let verificationPending = false;
let verificationTimer;
function renderVerificationWait() {
  clearTimeout(verificationTimer);
  const seconds = Math.max(0, Math.ceil((verificationUntil - Date.now()) / 1000));
  const countdown = seconds > 60 ? Math.floor(seconds / 60) + '分' + seconds % 60 + '秒' : seconds + '秒';
  const label = verificationPending ? '发送中…' : !seconds ? '发送验证邮件' :
    (verificationHourly ? '已达上限 · ' : '') + countdown + '后重发';
  for (const id of ['profile-verify-email', 'nowpay-verify-email', 'invite-redeem-verify']) {
    const button = document.getElementById(id);
    const verified = Boolean(currentUser?.email_verified);
    button.disabled = verified || verificationPending || seconds > 0;
    (id === 'profile-verify-email' ? $('#profile-verify-email-state') : button).textContent = verified ? '已验证' : label;
  }
  if (seconds) verificationTimer = setTimeout(renderVerificationWait, 1000);
}
function setVerificationWait(wait) {
  if (!wait?.retry_after) return;
  verificationUntil = Date.now() + wait.retry_after * 1000;
  verificationHourly = wait.hourly;
  renderVerificationWait();
}
async function sendEmailVerification(button, status) {
  if (button.disabled || verificationPending || Date.now() < verificationUntil) return;
  verificationPending = true;
  renderVerificationWait();
  status.hidden = false;
  status.dataset.state = 'sending';
  status.textContent = '正在发送验证邮件…';
  try {
    const result = await api('/api/auth/verify-email/send', { method: 'POST' });
    setVerificationWait(result);
    status.dataset.state = 'sent';
    status.textContent = result.message || '请打开邮件中的链接完成验证。';
  } catch (error) {
    setVerificationWait(error);
    status.dataset.state = 'error';
    status.textContent = error.hourly ? '已达每小时发送上限，请先查看收件箱和垃圾邮件。' : error.message;
  } finally {
    verificationPending = false;
    renderVerificationWait();
  }
}

async function loadAccountSecurity() {
  try {
    const settings = await api('/api/auth/security');
    const emailButton = $('#profile-verify-email');
    emailButton.hidden = !settings.email_enabled;
    emailButton.disabled = currentUser.email_verified;
    emailButton.classList.toggle('security-confirmed', Boolean(currentUser.email_verified));
    if (settings.verification_wait?.retry_after) setVerificationWait(settings.verification_wait);
    else renderVerificationWait();
    for (const button of $$('[data-bind-provider]')) {
      const provider = button.dataset.bindProvider;
      button.hidden = !settings.providers.includes(provider) && !settings.linked.includes(provider);
      button.disabled = settings.linked.includes(provider);
      button.classList.toggle('security-confirmed', button.disabled);
      button.querySelector('em').textContent = button.disabled ? '已绑定' : '绑定';
    }
  } catch {
    // Preserve the account controls already shown if the extra settings request fails.
  }
}

const bindingDialog = $('#oauth-bind-dialog');
const bindingStatus = $('#oauth-bind-status');
bindingDialog.addEventListener('close', () => $('#oauth-bind-form').reset());
for (const button of $$('[data-bind-provider]')) {
  button.addEventListener('click', () => {
    bindingDialog.dataset.provider = button.dataset.bindProvider;
    const name = button.querySelector('.settings-link-main').textContent.trim();
    $('#oauth-bind-title').textContent = '绑定 ' + name;
    $('#oauth-bind-description').textContent = (currentUser.has_password
      ? '绑定后可用 ' + name + ' 登录 ArtCat。请先用 ArtCat 密码确认身份，再前往 ' + name + ' 授权。'
      : '请在登录 ArtCat 后 10 分钟内发起绑定。') + '两个账号的邮箱须一致。';
    $('#oauth-bind-form').reset();
    $('#oauth-bind-password-field').hidden = !currentUser.has_password;
    $('#oauth-bind-password').required = currentUser.has_password;
    bindingStatus.textContent = '';
    bindingDialog.showModal();
  });
}
$('#oauth-bind-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('#oauth-bind-submit');
  bindingDialog.setAttribute('aria-busy', 'true');
  button.disabled = true;
  bindingStatus.textContent = '';
  try {
    const provider = bindingDialog.dataset.provider;
    const result = await api('/api/auth/oauth/' + provider + '/bind', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: $('#oauth-bind-password').value }),
    });
    $('#oauth-bind-form').reset();
    location.assign(result.url);
  } catch (error) {
    bindingStatus.textContent = error.message;
  } finally {
    bindingDialog.removeAttribute('aria-busy');
    button.disabled = false;
  }
});

function showAccountSecurityResult() {
  const url = new URL(location.href);
  const binding = url.searchParams.get('oauth_bind');
  if (!binding && !url.searchParams.has('email_verified')) return;
  const messages = {
    linked: '第三方账号绑定成功。',
    denied: '已取消绑定。',
    email_mismatch: '第三方账号的邮箱与当前 ArtCat 账号不一致。',
    identity_in_use: '这个第三方账号已绑定，或你已绑定同平台的另一个账号。',
    session_expired: '请重新登录，再发起绑定。',
  };
  url.searchParams.delete('email_verified');
  url.searchParams.delete('oauth_bind');
  history.replaceState(history.state, '', url);
  showView('settings');
  const status = binding ? $('#profile-security-status') : $('#profile-email-feedback');
  status.dataset.state = !binding || binding === 'linked' ? 'sent' : 'error';
  status.hidden = false;
  status.textContent = binding ? (messages[binding] || '暂未完成绑定，请重试。') : '邮箱验证成功。';
}

$('#nowpay-open').addEventListener('click', openNowPay);
function enableDialogDismiss(dialog) {
  let pressedOutside = false;
  const pending = () => dialog.getAttribute('aria-busy') === 'true';
  dialog.addEventListener('click', event => {
    if (pending()) event.stopImmediatePropagation();
  }, true);
  dialog.addEventListener('cancel', event => { if (pending()) event.preventDefault(); });
  function outside(event) {
    if (event.target !== dialog) return false;
    const rect = dialog.getBoundingClientRect();
    return event.clientX < rect.left || event.clientX >= rect.right ||
      event.clientY < rect.top || event.clientY >= rect.bottom;
  }
  dialog.addEventListener('pointerdown', event => {
    pressedOutside = event.button === 0 && outside(event);
  });
  dialog.addEventListener('pointercancel', () => { pressedOutside = false; });
  dialog.addEventListener('click', event => {
    if ((pressedOutside && outside(event)) || event.target.closest('[data-dismiss]')) dialog.close();
    pressedOutside = false;
  });
}
for (const id of ['nowpay-dialog', 'credit-history-dialog', 'profile-fields', 'logout-dialog',
                  'adult-ack-dialog', 'delete-account-dialog', 'oauth-bind-dialog',
                  'change-password-dialog', 'sessions-dialog', 'session-confirm', 'member-benefits-dialog', 'member-purchase-dialog']) {
  enableDialogDismiss(document.getElementById(id));
}
$('#nowpay-refresh').addEventListener('click', refreshNowPay);
$('#nowpay-buy').addEventListener('click', () => {
  const option = $('#nowpay-options input:checked');
  if (option) createNowPayPurchase(option.value);
});
$('#nowpay-options').addEventListener('change', () => {
  if ($('#nowpay-checkout').hidden) return;
  $('#nowpay-checkout').hidden = true;
  $('#nowpay-status').textContent = '';
});
$('#nowpay-qr').addEventListener('error', event => {
  event.currentTarget.hidden = true;
  $('#nowpay-scan-label').textContent = '二维码加载失败，请重新获取。';
});
$('#nowpay-verify-email').addEventListener('click', event =>
  sendEmailVerification(event.currentTarget, $('#nowpay-email-feedback')));
$('#profile-verify-email').addEventListener('click', event =>
  sendEmailVerification(event.currentTarget, $('#profile-email-feedback')));
window.addEventListener('focus', () => {
  if (nowpayEnabled && $('#nowpay-dialog').open &&
      (!$('#nowpay-checkout').hidden || !$('#nowpay-verification').hidden)) refreshNowPay();
});

function showAuthGate() {
  const gate = $('#auth-gate');
  if (gate) gate.hidden = false;
}

function hideAuthGate() {
  const gate = $('#auth-gate');
  if (gate) gate.hidden = true;
}

function renderAccount() {
  const box = $('#account-box');
  if (!box || !currentUser) return;
  box.hidden = false;
  $('#hud-balance').hidden = false;
  const profile = readLocalProfile();
  const shownName = String(profile.nickname || shortAccountName(currentUser) || currentUser.email);
  const creditsText =
    currentUser.status === 'active' ? String(currentUser.credits) :
    currentUser.status === 'pending' ? '请验证邮箱激活账号' : '已封禁';
  $('#account-email').textContent = shownName;
  $('#hud-account-name').textContent = shownName;
  const creditsEl = $('#account-credits');
  creditsEl.textContent = creditsText;
  renderCreditCenter();
  creditsEl.dataset.state = currentUser.status === 'active' ? 'ok' : 'warn';
  applyAvatarView($('#account-avatar'), profile.avatar, shownName.slice(0, 1).toUpperCase());
  const profileBtn = $('#account-profile-btn');
  if (profileBtn) profileBtn.title = '个人设置';
  const admin = currentUser.role === 'admin';
  const adminNav = $('#admin-nav');
  if (adminNav) adminNav.hidden = !admin;
  // 登录/刷新后立刻把「获取会员」和 GPU 灯的显示对齐，不等用户进设置页
  renderHudMember();
  startGpuStatusPolling();
}

async function refreshAuth() {
  try {
    const early = window.__earlyAuthPromise;
    window.__earlyAuthPromise = null;
    const r = (early ? await early : null) || await fetch('api/auth/me', { cache: 'no-store' });
    if (!r.ok) { currentUser = null; showAuthGate(); return false; }
    const data = await r.json();
    currentUser = data.user;
    csrfToken = data.csrf || '';
    adultUnlocked = restoreAdultVisibility();
    applyAdultGate();
    hideAuthGate();
    renderAccount();
    initNowPay();
    loadProfile();
    loadAccountSecurity();
    showAccountSecurityResult();
    loadFavoritesForUser();
    loadLibraryFavorites();
    return true;
  } catch (e) {
    showAuthGate();
    return false;
  }
}

$('#auth-form').addEventListener('submit', async event => {
  event.preventDefault();
  const body = {
    email: $('#auth-email').value.trim(),
    password: $('#auth-password').value,
  };
  $('#auth-error').textContent = '';
  try {
    const r = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || '操作失败');
    window.location.reload();
  } catch (e) {
    $('#auth-error').textContent = e.message;
  }
});

const logoutDialog = $('#logout-dialog');
function requestLogout() {
  $('#account-card').open = false;
  $('#logout-error').textContent = '';
  logoutDialog.showModal();
  logoutDialog.querySelector('.mini').focus();
}
$('#account-logout').addEventListener('click', requestLogout);
$('#profile-logout').addEventListener('click', requestLogout);
$('#logout-confirm').addEventListener('click', async event => {
  const button = event.currentTarget;
  button.disabled = true;
  logoutDialog.setAttribute('aria-busy', 'true');
  try {
    const response = await fetch('api/auth/logout', { method: 'POST' });
    if (!response.ok) throw new Error();
    window.location.reload();
  } catch {
    logoutDialog.removeAttribute('aria-busy');
    $('#logout-error').textContent = '退出失败，请稍后重试。';
    button.disabled = false;
  }
});

/* ---------- 注销账号 ---------- */
// 两步确认：密码 + 把自己的邮箱打一遍。删除不可恢复，误点代价太大。
function openDeleteAccountDialog() {
  if (!currentUser) return;
  const dlg = $('#delete-account-dialog');
  if (!dlg) return;
  $('#del-account-error').textContent = '';
  $('#del-account-password').value = '';
  $('#del-account-email').value = '';
  // 只用社交登录的账号没有密码：那一行直接藏起来，别让人对着空框发愁。
  const pwdRow = $('#del-account-password-row');
  const needPwd = currentUser.has_password !== false;
  if (pwdRow) pwdRow.hidden = !needPwd;
  $('#del-account-email').placeholder = currentUser.email || '';
  dlg.showModal();
  (needPwd ? $('#del-account-password') : $('#del-account-email')).focus();
}
function closeDeleteAccountDialog() {
  const dlg = $('#delete-account-dialog');
  if (dlg?.open) dlg.close();
}
function clearDeletionFields() {
  if ($('#del-account-password')) $('#del-account-password').value = '';
  if ($('#del-account-email')) $('#del-account-email').value = '';
  if ($('#del-account-error')) $('#del-account-error').textContent = '';
}
$('#profile-delete-account').addEventListener('click', openDeleteAccountDialog);
$('#del-account-close').addEventListener('click', closeDeleteAccountDialog);
$('#del-account-cancel').addEventListener('click', closeDeleteAccountDialog);
$('#delete-account-dialog').addEventListener('close', clearDeletionFields);
$('#del-account-confirm').addEventListener('click', async () => {
  const btn = $('#del-account-confirm');
  const errEl = $('#del-account-error');
  const typed = $('#del-account-email').value.trim();
  errEl.textContent = '';
  if (typed.toLowerCase() !== String(currentUser?.email || '').toLowerCase()) {
    errEl.textContent = '邮箱不一致，请原样输入你的注册邮箱';
    return;
  }
  btn.disabled = true;
  document.getElementById('delete-account-dialog').setAttribute('aria-busy', 'true');
  try {
    await api('api/auth/delete-account', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: $('#del-account-password').value, confirm_email: typed }),
    });
    closeDeleteAccountDialog();
    toast('账号已注销');
    setTimeout(() => window.location.reload(), 800);
  } catch (e) {
    errEl.textContent = e.message;
  } finally {
    document.getElementById('delete-account-dialog').removeAttribute('aria-busy');
    btn.disabled = false;
  }
});

$('#account-profile-btn').addEventListener('click', () => {
  $('#account-card').open = false;
  showView('settings');
  window.scrollTo(0, 0);
});
document.addEventListener('click', event => {
  const menu = $('#account-card');
  if (menu.open && !menu.contains(event.target)) menu.open = false;
});
$('#account-card').addEventListener('keydown', event => {
  if (event.key === 'Escape' && event.currentTarget.open) {
    event.currentTarget.open = false;
    event.currentTarget.querySelector('summary').focus();
  }
});

function closeChangePasswordDialog() {
  const dlg = $('#change-password-dialog');
  if (dlg?.open) dlg.close();
  $('#chpwd-form')?.reset();
  if ($('#chpwd-error')) $('#chpwd-error').textContent = '';
}
$('#profile-change-password').addEventListener('click', () => {
  if (!currentUser) return;
  const dlg = $('#change-password-dialog');
  if (!dlg) return;
  $('#chpwd-form').reset();
  $('#chpwd-error').textContent = '';
  dlg.showModal();
  $('#chpwd-old').focus();
});
$('#chpwd-close').addEventListener('click', closeChangePasswordDialog);
$('#chpwd-cancel').addEventListener('click', closeChangePasswordDialog);
$('#change-password-dialog').addEventListener('close', () => $('#chpwd-form').reset());
/* 密码强度预检：与后端 password_problem 同规则。前端只负责给提示，后端才是门。 */
const PWD_MIN = 8;
const WEAK_PASSWORDS = new Set([
  '12345678', '123456789', '1234567890', '12341234', '123123123', '11111111',
  '00000000', '88888888', '66666666', 'password', 'password1', 'password12',
  'password123', 'password1234', 'passw0rd', 'p@ssw0rd', 'passw0rd1',
  'qwerty', 'qwerty123', 'qwertyuiop', 'qwerty12345', 'asdfghjkl', 'zxcvbnm',
  'abc123', 'abc123456', 'abcd1234', 'a123456', 'a1234567', 'a123456789',
  'aa123456', 'aa123456789', '1qaz2wsx', '1qazxsw2', '1q2w3e4r', 'qazwsx123',
  'iloveyou', 'iloveyou1', 'woaini', 'woaini1314', 'woaini520', '5201314',
  '1314520', '5201314520', 'qq123456', 'qq123456789', 'admin123', 'admin1234',
  'admin888', 'administrator', 'root1234', 'test1234', 'guest1234', 'letmein',
  'letmein1', 'welcome', 'welcome1', 'welcome123', 'monkey123', 'dragon123',
  'football', 'baseball', 'sunshine', 'princess', 'shadow123', 'master123',
  'superman', 'batman123', 'trustno1', 'starwars', 'whatever', 'changeme',
  'changeme123', 'default123', 'temp1234', 'temp123456', 'testtest', 'mypassword',
]);
    /* 弱密码模式识别：与后端 _is_sequential / _is_all_weak_tokens 对齐。
       门槛降到 8 位后，abc12345 / qwer1234 这类刚好能过长度检查，
       前端如果不跟着拦，就会出现「前端说可以、提交后被拒」的割裂。*/
    const PWD_ALNUM_SEQ = ['0123456789', '9876543210',
      'abcdefghijklmnopqrstuvwxyz', 'zyxwvutsrqponmlkjihgfedcba'];
    const PWD_KB_ROWS = ['qwertyuiop', 'asdfghjkl', 'zxcvbnm'];
    const PWD_WEAK_TOKENS = new Set(['abc', 'abcd', 'abcde', 'admin', 'root',
      'test', 'guest', 'user', 'pass', 'passwd', 'password', 'pwd', 'login',
      'welcome', 'qwerty', 'qwer', 'asdf', 'zxcv', 'ilove', 'love', 'loveyou',
      'woaini', '520', '1314', '521', '888', '666', '999', '000',
      '1qaz', '2wsx', '1q2w', '3e4r', 'qaz', 'wsx', 'edc', 'zaq']);

    function seqRunAt(text, i, direction, minRun) {
      let run = 0;
      while (run < minRun && i + run < text.length) {
        const pos = direction.indexOf(text[i + run]);
        if (pos < 0) break;
        if (run > 0) {
          const prev = direction.indexOf(text[i + run - 1]);
          if (prev < 0 || pos !== prev + 1) break;
        }
        run += 1;
      }
      return run;
    }

    function looksSequential(lower, minRun) {
      minRun = minRun || 4;
      const srcs = PWD_ALNUM_SEQ.concat(PWD_KB_ROWS.map(r => r + r.split('').reverse().join('')));
      let i = 0;
      while (i < lower.length) {
        let matched = 0;
        for (const src of srcs) {
          for (const dir of [src, src.split('').reverse().join('')]) {
            matched = Math.max(matched, seqRunAt(lower, i, dir, minRun));
          }
        }
        if (matched < minRun) return false;
        i += matched;
      }
      return true;
    }

    function allWeakTokens(lower, maxLen) {
      maxLen = maxLen || 12;
      const n = lower.length;
      if (n < 4 || n > maxLen) return false;
      const reach = new Array(n + 1).fill(false);
      reach[0] = true;
      for (let i = 0; i < n; i++) {
        if (!reach[i]) continue;
        for (const tok of PWD_WEAK_TOKENS) {
          if (lower.startsWith(tok, i)) reach[i + tok.length] = true;
        }
        for (const src of PWD_ALNUM_SEQ) {
          for (const dir of [src, src.split('').reverse().join('')]) {
            for (let len = 3; len <= n - i; len++) {
              if (seqRunAt(lower, i, dir, len) === len) reach[i + len] = true;
            }
          }
        }
        for (const row of PWD_KB_ROWS) {
          for (const dir of [row, row.split('').reverse().join('')]) {
            for (let len = 3; len <= n - i; len++) {
              if (seqRunAt(lower, i, dir, len) === len) reach[i + len] = true;
            }
          }
        }
      }
      if (reach[n]) return true;
      return Boolean(reach[n - 1] || reach[n - 2]);
    }

function passwordWeakness(pwd, email) {
  if (pwd.length < PWD_MIN) return '密码至少 ' + PWD_MIN + ' 位';
  const lower = pwd.toLowerCase();
  if (WEAK_PASSWORDS.has(lower)) return '这个密码太常见，很容易被猜中，请换一个';
  if (/^\d+$/.test(pwd)) return '密码不能全是数字';
  if (new Set(pwd).size <= 2) return '密码重复字符太多，请换一个';
      if (looksSequential(lower) || allWeakTokens(lower)) {
        return '这个密码是连续字符或常见片段组合，太容易被猜中，请换一个';
      }
  const local = String(email || '').toLowerCase().split('@')[0];
  if (local.length >= 4 && lower.includes(local)) return '密码不能包含你的邮箱或昵称';
  return '';
}
$('#chpwd-form').addEventListener('submit', async event => {
  event.preventDefault();
  const oldPassword = $('#chpwd-old').value;
  const newPassword = $('#chpwd-new').value;
  const confirmPassword = $('#chpwd-confirm').value;
  const errEl = $('#chpwd-error');
  const submitBtn = $('#chpwd-submit');
  errEl.textContent = '';
  const weak = passwordWeakness(newPassword, currentUser?.email || currentUser?.display_name || '');
  if (weak) {
    errEl.textContent = weak;
    return;
  }
  if (newPassword === oldPassword) {
    errEl.textContent = '新密码不能与当前密码相同';
    return;
  }
  if (newPassword !== confirmPassword) {
    errEl.textContent = '两次输入的新密码不一致';
    return;
  }
  submitBtn.disabled = true;
  try {
    await api('api/auth/change-password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    });
    closeChangePasswordDialog();
    toast('密码已修改');
  } catch (e) {
    errEl.textContent = e.message;
  } finally {
    submitBtn.disabled = false;
  }
});

/* ---------- 登录设备 ---------- */
// 把 User-Agent 归成「系统 · 浏览器」；不用猜太细，认得出“这是不是我用的设备”就够。
function deviceLabel(ua) {
  const s = String(ua || '');
  if (!s || s === 'None') return '未知设备';
  const os = /Windows NT/i.test(s) ? 'Windows'
    : /Android/i.test(s) ? 'Android'
    : /iPhone|iPad|iPod/i.test(s) ? 'iOS'
    : /Mac OS X/i.test(s) ? 'macOS'
    : /CrOS/i.test(s) ? 'ChromeOS'
    : /Linux/i.test(s) ? 'Linux' : '';
  const br = /Edg\//i.test(s) ? 'Edge'
    : /OPR\/|Opera/i.test(s) ? 'Opera'
    : /Chrome\//i.test(s) ? 'Chrome'
    : /Firefox\//i.test(s) ? 'Firefox'
    : /Safari\//i.test(s) ? 'Safari' : '';
  return [os, br].filter(Boolean).join(' · ') || '未知设备';
}
function fmtDeviceTime(iso) {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return String(iso || '—');
  return d.toLocaleString('zh-CN', { hour12: false });
}
async function loadSessions() {
  const list = $('#sd-list');
  const errEl = $('#sd-error');
  errEl.textContent = '';
  list.textContent = '加载中…';
  let rows = [];
  try {
    rows = (await api('api/auth/sessions')).sessions || [];
  } catch (e) {
    list.textContent = '';
    errEl.textContent = e.message;
    return;
  }
  list.replaceChildren();
  if (!rows.length) {
    list.textContent = '没有有效登录。';
    return;
  }
  for (const row of rows) {
    const wrap = document.createElement('div');
    wrap.className = 'session-row' + (row.current ? ' is-current' : '');
    const grow = document.createElement('div');
    grow.className = 'grow';
    const title = document.createElement('b');
    title.textContent = deviceLabel(row.user_agent) + (row.current ? '（当前设备）' : '');
    const ip = document.createElement('span');
    ip.textContent = `${row.ip || '未知 IP'} · 登录于 ${fmtDeviceTime(row.created_at)}`;
    const exp = document.createElement('span');
    exp.textContent = `有效期至 ${fmtDeviceTime(row.expires_at)}`;
    grow.append(title, ip, exp);
    wrap.append(grow);
    if (!row.current) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'mini';
      btn.textContent = '退出';
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          if (!await confirmSessionExit('确定退出 ' + deviceLabel(row.user_agent) + ' 吗？该设备需要重新登录。')) { btn.disabled = false; return; }
          await api('api/auth/sessions/revoke', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: row.id }),
          });
          await loadSessions();
        } catch (e) {
          errEl.textContent = e.message;
          btn.disabled = false;
        }
      });
      wrap.append(btn);
    }
    list.append(wrap);
  }
}
function openSessionsDialog() {
  if (!currentUser) return;
  const dlg = $('#sessions-dialog');
  if (!dlg) return;
  $('#sd-error').textContent = '';
  dlg.showModal();
  loadSessions();
}
$('#profile-sessions').addEventListener('click', openSessionsDialog);

/* ---------- 会员权益：无审查内容 ---------- */
async function submitAdultAck() {
  const btn = $('#adult-ack-confirm');
  const err = $('#adult-ack-error');
  err.textContent = '';
  btn.disabled = true;
  document.getElementById('adult-ack-dialog').setAttribute('aria-busy', 'true');
  try {
    if (!isMember()) return;
    if (!adultAccessAllowed()) {
      const res = await api('api/adult/ack', { method: 'POST' });
      if (!res.adult_access) throw new Error('暂时无法开启无审查内容。');
      currentUser.adult_access = true;
    }
    $('#adult-ack-dialog').close();
    setAdultVisibility(true);
    refreshAdultCatalogs().catch(() => {});
    toast('已开启无审查内容，请注意不要向未成年人展示。', 'ok');
  } catch (e) {
    err.textContent = e.message || '确认失败，请稍后重试';
  } finally {
    document.getElementById('adult-ack-dialog').removeAttribute('aria-busy');
    btn.disabled = false;
  }
}

$('#profile-adult').addEventListener('click', () => {
  if (!isMember()) return showBenefits(1, true);
  if (!adultUnlocked) {
    $('#adult-ack-error').textContent = '';
    $('#adult-ack-dialog').showModal();
    $('#adult-ack-cancel').focus();
    return;
  }
  setAdultVisibility(false);
  toast('已隐藏无审查内容', 'ok');
});
$('#adult-ack-close').addEventListener('click', () => $('#adult-ack-dialog').close());
$('#adult-ack-cancel').addEventListener('click', () => $('#adult-ack-dialog').close());
$('#adult-ack-confirm').addEventListener('click', submitAdultAck);

/* ---------- 兑换码：领取赠送积分 ---------- */
let inviteRedeeming = false;
async function submitInviteRedeem(inline = false) {
  if (inviteRedeeming || !currentUser) return;
  const btn = inline ? $('#profile-invite') : $('#invite-redeem-confirm');
  const verifyBtn = $('#invite-redeem-verify');
  const err = inline ? $('#profile-invite-status') : $('#invite-redeem-error');
  const input = inline ? $('#profile-invite-code') : $('#invite-redeem-code');
  const code = input.value.trim();
  err.textContent = '';
  verifyBtn.hidden = true;
  $('#invite-redeem-verify-status').hidden = true;
  if (!code) { err.textContent = '请输入兑换码'; return; }
  inviteRedeeming = true;
  btn.disabled = true;
  try {
    const res = await api('api/auth/redeem-invite', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code }),
    });
    if ($('#invite-redeem-dialog').open) $('#invite-redeem-dialog').close();
    $('#invite-redeem-code').value = '';
    $('#profile-invite-code').value = '';
    $('#profile-invite-status').textContent = '';
    if (res.user) currentUser = res.user;
    renderAccount();
    initNowPay();
    loadProfile();
    const added = Number(res.credits_added || 0);
    const rewards = [];
    if (added > 0) rewards.push(`到账 ${added} 积分`);
    toast(rewards.length ? rewards.join('，') : '兑换成功', 'ok');
  } catch (e) {
    const message = e.message || '兑换失败，请稍后重试';
    err.textContent = message;
    if (inline && e.code === 'email_unverified') {
      $('#invite-redeem-code').value = code;
      $('#invite-redeem-error').textContent = message;
      $('#invite-redeem-dialog').showModal();
    }
    verifyBtn.hidden = e.code !== 'email_unverified';
  } finally {
    inviteRedeeming = false;
    btn.disabled = false;
  }
}

$('#profile-invite-form').addEventListener('submit', event => {
  event.preventDefault();
  submitInviteRedeem(true);
});
$('#invite-redeem-close').addEventListener('click', () => $('#invite-redeem-dialog').close());
$('#invite-redeem-cancel').addEventListener('click', () => $('#invite-redeem-dialog').close());
$('#invite-redeem-dialog').addEventListener('click', event => {
  if (event.target === $('#invite-redeem-dialog')) $('#invite-redeem-dialog').close();
});
$('#invite-redeem-confirm').addEventListener('click', () => submitInviteRedeem());
$('#invite-redeem-verify').addEventListener('click', event =>
  sendEmailVerification(event.currentTarget, $('#invite-redeem-verify-status')));
$('#invite-redeem-code').addEventListener('keydown', event => {
  if (event.key === 'Enter') { event.preventDefault(); submitInviteRedeem(); }
});

/* ---------- 顶部 GPU 状态灯 ----------
   后端 = /api/gpu/status（服务端缓存 15 秒），所以就算几十个页面一起轮询，
   每 15 秒也最多只 SSH 到 GPU 机器一次。页面隐藏时不轮询。 */
let gpuTimer = null;
let gpuBusy = false;
async function refreshGpuStatus() {
  const hud = $('#studio-hud');
  const text = $('#hud-gpu-text');
  const indicator = $('#hud-gpu');
  if (!hud || !text || gpuBusy) return;
  gpuBusy = true;
  try {
    const s = await api('api/gpu/status');
    const state = ['ready', 'ssh', 'down', 'checking'].includes(s.state) ? s.state : 'down';
    hud.dataset.gpu = state;
    text.textContent = s.label || '未知';
    if (indicator) {
      const age = Number(s.age) > 0 ? `\n（${Math.round(Number(s.age))} 秒前的检测结果）` : '';
      indicator.title = (s.detail || '') + age;
    }
  } catch (e) {
    hud.dataset.gpu = 'down';
    text.textContent = '检测失败';
    if (indicator) indicator.title = e.message || '请求失败';
  } finally {
    gpuBusy = false;
  }
}
function startGpuStatusPolling() {
  if (gpuTimer) return;
  refreshGpuStatus();
  gpuTimer = setInterval(() => {
    if (document.visibilityState === 'visible') refreshGpuStatus();
  }, 30000);
  // 切回标签页时立刻补一次：手机/后台多开时状态很容易过期
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') refreshGpuStatus();
  });
}

/* ---------- 一次性会员购买 ---------- */
let memberQueryBusy = false;
async function refreshMemberPurchase() {
  if (memberQueryBusy) return;
  memberQueryBusy = true;
  const status = $('#member-purchase-status');
  $('#member-purchase-refresh').disabled = true;
  const refresh = $('#member-purchase-refresh');
  refresh.textContent = '刷新开通状态';
  status.textContent = '正在查询开通状态…';
  $('#member-purchase-checkout').hidden = true;
  try {
    const result = await api('api/nowpay/member', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    if (result.is_member) {
      status.textContent = '会员已开通';
      currentUser.is_member = true;
      renderAccount();
      loadProfile();
      refresh.textContent = '完成';
      $('#member-purchase-qr').removeAttribute('src');
      return;
    }
    if (result.decision === 'PURCHASE_REQUIRED' && result.purchase_qr_code) {
      $('#member-purchase-qr').src = result.purchase_qr_code;
      const mobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
      $('#member-purchase-link').hidden = !mobile;
      if (mobile) $('#member-purchase-link').href = result.purchase_url;
      else $('#member-purchase-link').removeAttribute('href');
      $('#member-purchase-checkout').hidden = false;
      status.textContent = '生图和视频仍按积分计费。';
      refresh.textContent = '我已付款，确认开通';
    } else status.textContent = '当前暂不可购买，请稍后重试。';
  } catch (error) { status.textContent = error.message; }
  finally { memberQueryBusy = false; $('#member-purchase-refresh').disabled = false; }
}
function showBenefits(index = -1, locked = false) {
  $('#account-card').open = false;
  if (!currentUser) return toast('请先登录账号。', 'warn');
  const member = isMember();
  const dialog = $('#member-benefits-dialog');
  $('#member-benefits-identity').textContent = currentUser.role === 'admin' ? '管理员 · 享有会员权益'
    : member ? '普通会员 · 已开通' : '一次性付费 · 不自动续费';
  const intro = dialog.querySelector('.member-benefits-intro');
  intro.hidden = !locked;
  intro.textContent = locked ? '开通普通会员后才能使用「无审查内容」。' : '';
  const items = dialog.querySelectorAll('.member-benefits-item');
  items.forEach((item, i) => item.classList.toggle('selected', i === index));
  $('#benefits-buy').hidden = member;
  $('#benefits-dismiss').textContent = member ? '我知道了' : '暂不开通';
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  if (!locked && items[index]) items[index].scrollIntoView({block:'nearest'});
}
function openMemberEntry() { showBenefits(); }
$('#profile-member-apply').addEventListener('click', openMemberEntry);
$('#sidebar-member-open').addEventListener('click', openMemberEntry);
document.querySelectorAll('.membership-benefit').forEach((button, index) => {
  button.addEventListener('click', () => showBenefits(index));
});
const purchaseDialog = $('#member-purchase-dialog');
$('#benefits-buy').addEventListener('click', () => {
  if (!currentUser || isMember()) return;
  $('#member-benefits-dialog').close();
  purchaseDialog.showModal();
  refreshMemberPurchase();
});
$('#purchase-details').addEventListener('click', () => {
  purchaseDialog.close();
  showBenefits();
});
$('#member-purchase-refresh').addEventListener('click', () => {
  if (isMember()) purchaseDialog.close();
  else refreshMemberPurchase();
});
window.addEventListener('focus', () => {
  if (purchaseDialog.open && !isMember()) refreshMemberPurchase();
});
$('#sd-close').addEventListener('click', () => $('#sessions-dialog').close());
function confirmSessionExit(message) {
  const dialog = $('#session-confirm');
  $('#session-confirm-body').textContent = message;
  dialog.returnValue = '';
  return new Promise(resolve => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
    dialog.showModal();
  });
}
$('#sd-revoke-others').addEventListener('click', async () => {
  const btn = $('#sd-revoke-others');
  if (!await confirmSessionExit('退出其他所有设备后，它们需要重新登录。当前设备将保持登录。')) return;
  btn.disabled = true;
  try {
    const r = await api('api/auth/sessions/revoke-others', { method: 'POST' });
    toast(r.removed ? `已退出 ${r.removed} 个设备` : '没有其他设备在登录');
    await loadSessions();
  } catch (e) {
    $('#sd-error').textContent = e.message;
  } finally {
    btn.disabled = false;
  }
});

function formatStorageMb(bytes) {
  const mb = (Number(bytes) || 0) / (1024 * 1024);
  return mb >= 1024 ? (mb / 1024).toFixed(2) + ' GB' : Math.round(mb) + ' MB';
}
function adminRow(user) {
  const row = document.createElement('div');
  row.className = 'admin-row';
  const usedTxt = formatStorageMb(user.storage_used_bytes);
  const quotaMb = Number(user.storage_quota_mb || 0);
  const quotaTxt = quotaMb > 0 ? (quotaMb >= 1024 && quotaMb % 1024 === 0 ? (quotaMb / 1024) + ' GB' : quotaMb + ' MB') : '不限';
  row.innerHTML = `<div class="grow"><b>${esc(user.email)}</b><span>#${esc(user.id)} · ${esc(user.display_name)} · ${esc(user.role)} · ${esc(user.status)} · 积分 ${user.credits} · 存储 ${usedTxt}/${quotaTxt} · ${user.is_member ? '会员' : '非会员'} · 无审查 ${user.adult_access ? '已开启' : user.is_member ? '会员可自助开启' : '需会员'}</span></div>`;
  const actions = document.createElement('div');
  actions.className = 'actions';
  const add = (label, fn) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'mini'; b.textContent = label;
    b.onclick = fn; actions.appendChild(b);
    return b;
  };
  if (user.status !== 'active') add('通过', () => adminAction(user.id, 'approve'));
  if (user.status !== 'blocked') add('封禁', () => adminAction(user.id, 'block'));
  if (user.status === 'blocked') add('解封', () => adminAction(user.id, 'unblock'));
  add(user.is_member ? '取消会员' : '开通会员', () => adminAction(user.id, 'member', { member: !user.is_member }));
  add('加积分', () => {
    const value = prompt('增加多少积分？', '10');
    if (value !== null) adminAction(user.id, 'credits', { delta: Number(value) || 0 });
  });
  add('配额', () => {
    const value = prompt('设置存储上限（MB，2048 = 2GB，0 = 不限）', String(quotaMb));
    if (value !== null && value.trim() !== '') adminAction(user.id, 'storage-quota', { quota_mb: Number(value) });
  });
  add('重置密码', () => {
    const value = prompt('输入新密码（至少 ' + PWD_MIN + ' 位，不能是常见密码或该用户的邮箱）');
    if (!value) return;
    const weak = passwordWeakness(value, user.email || '');
    if (weak) { toast(weak, 'warn'); return; }
    adminAction(user.id, 'reset-password', { password: value });
  });
  // 删账号：内容一起删，所以必须让对方把邮箱原样打一遍再执行。
  add('删除', async () => {
    const typed = prompt(`删除 ${user.email}？\n\nTA 的全部生成记录、图片视频、素材与提示词都会一起删除，不可恢复。\n\n确认请原样输入邮箱：`, '');
    if (typed === null) return;
    try {
      const r = await api(`api/admin/users/${user.id}/delete`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_email: typed.trim() }),
      });
      const p = r.purged || {};
      toast(`已删除 ${r.deleted?.email || user.email}：${p.jobs || 0} 个任务 / ${p.files || 0} 个文件`, 'ok');
      await loadAdmin();
    } catch (e) { toast(e.message, 'warn'); }
  }).classList.add('danger');
  row.appendChild(actions);
  return row;
}

async function adminAction(userId, action, body = {}) {
  try {
    await api(`api/admin/users/${userId}/${action}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    await loadAdmin();
  } catch (e) { toast(e.message, 'warn'); }
}

async function loadAdmin() {
  if (!currentUser || currentUser.role !== 'admin') return;
  try {
    const users = await api('api/admin/users');
    const box = $('#admin-users');
    box.replaceChildren(...users.users.map(adminRow));
    const invites = await api('api/admin/invites');
    const invBox = $('#admin-invites');
    invBox.replaceChildren(...invites.invites.map(item => {
      const row = document.createElement('div');
      row.className = 'admin-row';
      const used = Number(item.uses_left) <= 0;
      row.innerHTML = `<div class="grow"><b>${esc(item.code)}</b><span>${used ? '已用掉 / 已停用' : '未使用'} · 一次性 · 赠送 ${item.credits_bonus || 0} 积分</span></div>`;
      const acts = document.createElement('div');
      acts.className = 'actions';
      const mk = (label, fn) => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'mini'; b.textContent = label;
        b.onclick = fn; acts.appendChild(b);
      };
      mk('改额度', async () => {
        const v = prompt('这个兑换码每次使用送多少积分？（当前 ' + (item.credits_bonus || 0) + '）', String(item.credits_bonus || 0));
        if (v === null) return;
        try {
          await api(`api/admin/invites/${encodeURIComponent(item.code)}/update`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ credits_bonus: Number(v) || 0 }),
          });
          await loadAdmin();
          toast('额度已更新', 'ok');
        } catch (e) { toast(e.message, 'warn'); }
      });
      // 一码一用，所以没有“用几次”。只剩「停用 / 启用」两态。
      const active = Number(item.uses_left) > 0;
      mk(active ? '停用' : '启用', async () => {
        try {
          await api(`api/admin/invites/${encodeURIComponent(item.code)}/update`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ uses_left: active ? 0 : 1 }),
          });
          await loadAdmin();
          toast(active ? '已停用' : '已启用', 'ok');
        } catch (e) { toast(e.message, 'warn'); }
      });
      mk('作废', async () => {
        if (!confirm('作废这个兑换码？已经到账的积分不受影响。')) return;
        try {
          await api(`api/admin/invites/${encodeURIComponent(item.code)}/revoke`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
          });
          await loadAdmin();
          toast('兑换码已作废', 'ok');
        } catch (e) { toast(e.message, 'warn'); }
      });
      row.appendChild(acts);
      return row;
    }));
    if (!invites.invites.length) invBox.innerHTML = '<p class="hint">暂无兑换码</p>';
  } catch (e) { toast(e.message, 'warn'); }
  loadAudit();
}

// 操作日志：只展示，不提供删改 —— 审计能被管理员改就失去意义了。
const AUDIT_LABELS = {
  'auth.register': '注册',
  'auth.login': '登录',
  'auth.login_fail': '登录失败',
  'auth.change_password': '改密码',
  'user.approve': '审核通过',
  'user.block': '封禁',
  'user.unblock': '解封',
  'user.credits': '改积分',
  'user.adult': '无审查权限',
  'user.quota': '改存储额度',
  'user.reset_password': '重置密码',
  'user.force_logout': '强制下线',
  'invite.create': '生成兑换码',
  'invite.revoke': '作废兑换码',
  'invite.update': '修改兑换码',
  'invite.redeem': '兑换赠送积分',
  'invite.redeem_fail': '兑换码无效',
  'user.member': '会员开通/取消',
  'auth.oauth_login': 'GitHub/Google 登录',
  'auth.oauth_register': '社交登录注册',
  'auth.oauth_bind': '社交账号绑定',
  'adult.ack': '确认 18+',
  'auth.oauth': '社交登录',
};
async function loadAudit() {
  if (!currentUser || currentUser.role !== 'admin') return;
  const box = $('#admin-audit');
  if (!box) return;
  try {
    const data = await api('api/admin/audit?limit=120');
    const logs = data.logs || [];
    if (!logs.length) { box.innerHTML = '<p class="hint">还没有记录</p>'; return; }
    box.replaceChildren(...logs.map(item => {
      const row = document.createElement('div');
      row.className = 'admin-row';
      const when = String(item.at || '').replace('T', ' ').slice(0, 19);
      const what = AUDIT_LABELS[item.action] || item.action;
      const who = item.actor_email || '匿名';
      const parts = [when, who, what];
      if (item.target) parts.push(item.target);
      if (item.detail) parts.push(item.detail);
      if (item.ip) parts.push(item.ip);
      row.innerHTML = `<div class="grow"><b>${esc(what)}</b><span>${esc(parts.join(' · '))}</span></div>`;
      return row;
    }));
  } catch (e) {
    box.innerHTML = '<p class="hint">加载失败：' + esc(e.message) + '</p>';
  }
}

$('#admin-users-refresh').addEventListener('click', loadAdmin);
$('#admin-audit-refresh').addEventListener('click', loadAudit);
$('#admin-invite-create').addEventListener('click', async () => {
  // 一个码只能用一次。要给多个人就多生成几个，各自独立叠加。
  const bonusRaw = prompt(
    '这个兑换码送多少积分？（必须大于 0）\n\n一个码只能用一次；要给多个人，请分别生成。',
    '500');
  if (bonusRaw === null) return;
  try {
    const res = await api('api/admin/invites', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        credits_bonus: Math.max(0, Math.min(1000000, Number(bonusRaw) || 0)),
      }),
    });
    await loadAdmin();
    toast(`兑换码已生成：${res.code}（一次性 · ${res.credits_bonus} 积分）`, 'ok');
  } catch (e) { toast(e.message, 'warn'); }
});

/* ---------- 初始化 ---------- */
setPlatform(state.platform);
let initMode = 'compose';
try {
  const saved = localStorage.getItem('studio.draft.mode');
  if (Object.hasOwn(promptDrawerModeCategories, saved)) initMode = saved;
} catch (e) { /* 忽略 */ }
function migrateRetiredSmartView(draft) {
  if (!Object.hasOwn(draft, 'viewChoice') && !draft.generated?.view) return draft;
  const { viewChoice, generated, ...rest } = draft;
  rest.text = draft.text.split('\n').filter(line => {
    if (line && line === generated?.view) return false;
    // Drafts saved before both references were selected may only have the preset text.
    return !(viewChoice && line.startsWith('视角：') &&
      line.endsWith('以此为最终摄影机位置，从该位置重新构图。姿势参考图只提供身体动作，头像参考图只提供人物身份。'));
  }).join('\n');
  if (generated) {
    const { view, ...sections } = generated;
    rest.generated = sections;
  }
  return rest;
}

(function restoreDraftForm() {
  const modes = Object.keys(promptDrawerModeCategories);
  for (const mode of modes) {
    try {
      const draft = JSON.parse(localStorage.getItem(promptDraftKey(mode)) || 'null');
      if (typeof draft?.text !== 'string') continue;
      let restored = draft;
      if (mode === 'compose') restored = repairComposeScene(draft);
      if (mode === 'smart_pose') restored = migrateRetiredSmartView(draft);
      if (restored !== draft) savePromptDraft(mode, restored);
      else state.promptDrafts[mode] = restored;
    } catch (e) { /* 忽略 */ }
  }
  if (!Object.keys(state.promptDrafts).length) {
    const previousMode = initMode === 'faceswap' ? 'edit' : initMode;
    for (const [mode, textKey, templateKey] of [
      [previousMode, 'studio.draft.prompt', 'studio.draft.tpl'],
      ['faceswap', 'studio.draft.fsPrompt', 'studio.draft.fsTpl'],
    ]) {
      try {
        const text = localStorage.getItem(textKey);
        if (text === null) continue;
        let template = null;
        try { template = JSON.parse(localStorage.getItem(templateKey) || 'null'); } catch (e) { /* 忽略 */ }
        savePromptDraft(mode, { text, template: template?.title ? template : null });
      } catch (e) { /* 忽略 */ }
    }
  }
  try {
    const ratio = localStorage.getItem('studio.draft.ratio');
    const count = localStorage.getItem('studio.draft.count');
    const videoSize = localStorage.getItem('studio.draft.videoSize');
    $('#compose-negative').value = localStorage.getItem('studio.draft.composeNegative') || '';
    if (ratio) $('#ratio').value = ratio;
    if (count) $('#count').value = count;
    if (videoSize) $('#i2v-size').value = videoSize;
  } catch (e) { /* 忽略 */ }
})();
$('#stage').innerHTML = $('#stage-idle').innerHTML;
setMode(initMode);
renderPicks();
renderPreviews();
applyAdultGate();
loadPrefs();
restoreDraftFiles();
refreshAuth().then(ok => {
  if (!ok) return;
  loadRecent();
  loadSettings(false);
  restoreWorkbenchJobs();
});
