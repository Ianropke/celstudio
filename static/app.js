/* CelStudio Frontend — Local 2D Hand-Drawn Animation Studio */

const state = {
  system: null,
  characters: [],
  charId: null,
  actionId: null,
  action: null,
  frameImages: new Map(), // file -> HTMLImageElement
  playing: true,
  frameIdx: 0,
  dir: 1,
  elapsedInFrame: 0,
  globalTime: 0,
  speed: 1.25,
  loopMode: 'loop',
  timingPreset: 'xsheet',
  bgMode: 'navy',
  opts: {
    glow: true,
    breath: true,
    onion: false,
    arc: false,
    pegbar: false,
    pins: true,
  },
  pinMode: false,
  pendingPin: null, // {x, y} normalized 0..1
  selectedCommentId: null,
  commentFilter: 'all',
  saveTimer: null,
  // Sequence playback (state chaining: e.g. idle -> step_present)
  seqQueue: null, // array of action IDs
  seqPos: 0,
  // v3: Gap Detector + non-destructive RIFE 2x/4x playback cache
  gaps: [],
  rifeFactor: 1,
  rifeSeq: null,
  rifePlayIdx: 0,
  rifeImages: new Map(),
  // v4: Undo / Redo history (35 steps)
  undoStack: [],
  redoStack: [],
  lastUndoKey: null,
  lastUndoTs: 0,
};

const $ = id => document.getElementById(id);

function captureCharSnapshot() {
  if (!state.action) return null;
  return JSON.stringify({
    name: state.action.name,
    speed: state.speed,
    loopMode: state.loopMode,
    frames: state.action.frames,
    comments: state.action.comments,
    frameIdx: state.frameIdx,
  });
}

function pushCharUndo(coalesceKey = null) {
  const snap = captureCharSnapshot();
  if (!snap) return;
  const now = Date.now();
  if (coalesceKey && state.lastUndoKey === coalesceKey && (now - state.lastUndoTs) < 550 && state.undoStack.length > 0) {
    state.lastUndoTs = now;
    return;
  }
  state.lastUndoKey = coalesceKey;
  state.lastUndoTs = now;
  state.undoStack.push(snap);
  if (state.undoStack.length > 35) state.undoStack.shift();
  state.redoStack.length = 0;
  window.syncUndoButtons();
}

function restoreCharSnapshot(snapStr) {
  const snap = JSON.parse(snapStr);
  state.action.name = snap.name;
  state.speed = snap.speed;
  state.loopMode = snap.loopMode;
  state.action.frames = snap.frames;
  state.action.comments = snap.comments;
  state.frameIdx = Math.max(0, Math.min((snap.frames || []).length - 1, snap.frameIdx || 0));
  $('actionNameInput').value = state.action.name || '';
  $('speedSlider').value = state.speed;
  $('speedReadout').textContent = state.speed.toFixed(2) + '×';
  $('loopModeSelect').value = state.loopMode;
  renderFilmstrip();
  syncInspectorToFrame();
  renderComments();
  renderCanvasPins();
  renderPromptSelects();
  populateStabilizeSelects();
  updateHud();
  scheduleSave();
}

function undoChar() {
  if (!state.undoStack.length || !state.action) return;
  const cur = captureCharSnapshot();
  if (cur) state.redoStack.push(cur);
  const prev = state.undoStack.pop();
  state.lastUndoKey = null;
  restoreCharSnapshot(prev);
  window.syncUndoButtons();
  toast('Fortrudt (Cmd+Z)');
}

function redoChar() {
  if (!state.redoStack.length || !state.action) return;
  const cur = captureCharSnapshot();
  if (cur) state.undoStack.push(cur);
  const next = state.redoStack.pop();
  state.lastUndoKey = null;
  restoreCharSnapshot(next);
  window.syncUndoButtons();
  toast('Gendannet (Cmd+Shift+Z)');
}

window.syncUndoButtons = function syncUndoButtons() {
  const uBtn = $('btnUndo');
  const rBtn = $('btnRedo');
  if (!uBtn || !rBtn) return;
  const isFilm = typeof filmState !== 'undefined' && filmState.active;
  const isScene = !isFilm && typeof sceneState !== 'undefined' && sceneState.active;
  const uLen = isFilm ? (filmState.undoStack?.length || 0) : (isScene ? (sceneState.undoStack?.length || 0) : state.undoStack.length);
  const rLen = isFilm ? (filmState.redoStack?.length || 0) : (isScene ? (sceneState.redoStack?.length || 0) : state.redoStack.length);
  uBtn.disabled = uLen === 0;
  rBtn.disabled = rLen === 0;
  uBtn.title = uLen ? `Fortryd (Cmd+Z · ${uLen} trin)` : 'Fortryd (Cmd+Z)';
  rBtn.title = rLen ? `Gendan (Cmd+Shift+Z · ${rLen} trin)` : 'Gendan (Cmd+Shift+Z)';
};

// Canvas setup
const canvas = $('stageCanvas');
const ctx = canvas.getContext('2d');
const tintCanvas = document.createElement('canvas');
const tintCtx = tintCanvas.getContext('2d');
const dpr = Math.min(window.devicePixelRatio || 1, 2);

function configureCanvasSize(w, h) {
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  tintCanvas.width = w;
  tintCanvas.height = h;
}

function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add('hidden'), 3200);
}

function setSaveStatus(mode) {
  const pill = $('savePill');
  pill.className = 'save-pill ' + mode;
  pill.textContent = mode === 'saving' ? 'Gemmer...' : mode === 'saved' ? 'Gemt lokalt ✓' : 'Gemt lokalt';
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function scheduleSave() {
  if (!state.charId || !state.actionId || !state.action) return;
  setSaveStatus('saving');
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(async () => {
    try {
      await api(`/api/characters/${state.charId}/actions/${state.actionId}`, {
        method: 'PUT',
        body: JSON.stringify({
          name: state.action.name,
          defaultSpeed: state.speed,
          loopMode: state.loopMode,
          glowEnabled: state.opts.glow,
          rifeExportFactor: state.rifeFactor,
          frames: state.action.frames,
          comments: state.action.comments,
        }),
      });
      setSaveStatus('saved');
      refreshSidebarMeta();
      // If RIFE 2x/4x is active, auto-rebuild against fresh content hash so stale frames never show!
      if (state.rifeFactor > 1) setRifeFactor(state.rifeFactor, true);
    } catch (e) {
      toast('Kunne ikke gemme: ' + e.message);
    }
  }, 350);
}

function getCurrentChar() {
  return state.characters.find(c => c.id === state.charId) || null;
}

function getActiveFrames() {
  if (!state.action) return [];
  return state.action.frames || [];
}

function getFrameDuration(frame) {
  if (!frame) return 100;
  if (state.timingPreset === 'on2s') return 83;
  if (state.timingPreset === 'on1s') return 42;
  if (state.timingPreset === 'inspect') return 200;
  return Number(frame.durationMs) || 100;
}

function preloadFrames(charId, actionId, frames) {
  const promises = frames.map(f => {
    const key = `${charId}/${actionId}/${f.file}`;
    if (state.frameImages.has(key)) return Promise.resolve();
    return new Promise(resolve => {
      const img = new Image();
      img.onload = () => { state.frameImages.set(key, img); resolve(); };
      img.onerror = () => resolve();
      img.src = `/api/characters/${charId}/actions/${actionId}/frames/${encodeURIComponent(f.file)}`;
    });
  });
  return Promise.all(promises);
}

function getFrameImg(frame) {
  if (!frame || !state.charId || !state.actionId) return null;
  return state.frameImages.get(`${state.charId}/${state.actionId}/${frame.file}`) || null;
}

async function init() {
  try {
    state.system = await api('/api/system');
    const fb = $('ffmpegBadge');
    if (state.system.ffmpeg) {
      fb.textContent = 'ffmpeg klar ✓';
      fb.className = 'badge badge-ok';
    } else {
      fb.textContent = 'Valgfri: brew install ffmpeg';
    }

    const res = await api('/api/characters');
    state.characters = res.characters || [];
    renderCharacterList();
    if (state.characters.length > 0) {
      const first = state.characters[0];
      const prefAction = first.actions.find(a => a.id === 'step_present') || first.actions[0];
      await selectCharacter(first.id, prefAction ? prefAction.id : null);
    }
  } catch (e) {
    toast('Opstartsfejl: ' + e.message);
  }
}

async function refreshSidebarMeta() {
  try {
    const res = await api('/api/characters');
    state.characters = res.characters || [];
    renderCharacterList();
    renderActionList();
  } catch (_) {}
}

function renderCharacterList() {
  const list = $('charList');
  list.innerHTML = '';
  state.characters.forEach(c => {
    const btn = document.createElement('button');
    btn.className = 'list-item' + (c.id === state.charId ? ' active' : '');
    btn.innerHTML = `
      <div style="min-width:0;">
        <div class="list-item-title">${escapeHtml(c.name)}</div>
        <div class="list-item-meta">${c.actions.length} handling${c.actions.length === 1 ? '' : 'er'}</div>
      </div>
      <span class="badge">${c.actions.reduce((s, a) => s + a.frameCount, 0)} fr</span>
    `;
    btn.addEventListener('click', () => {
      const a0 = c.actions.find(a => a.id === 'step_present') || c.actions[0];
      selectCharacter(c.id, a0 ? a0.id : null);
    });
    list.appendChild(btn);
  });
}

function renderCharCard() {
  const c = getCurrentChar();
  if (!c) return;
  const img = $('masterPreview');
  if (c.hasMaster) {
    img.src = `/api/characters/${c.id}/master.png?v=${Date.now()}`;
    img.style.display = 'block';
  } else {
    img.style.display = 'none';
  }
  $('charDescText').textContent = c.description || 'Ingen beskrivelse endnu.';
  const pal = $('charPalette');
  pal.innerHTML = '';
  Object.entries(c.palette || {}).forEach(([name, hex]) => {
    const chip = document.createElement('span');
    chip.className = 'swatch-chip';
    chip.innerHTML = `<span class="swatch-dot" style="background:${escapeHtml(hex)}"></span>${escapeHtml(name)}`;
    pal.appendChild(chip);
  });
}

function renderActionList() {
  const c = getCurrentChar();
  const list = $('actionList');
  list.innerHTML = '';
  if (!c) return;
  c.actions.forEach(a => {
    const btn = document.createElement('button');
    btn.className = 'list-item' + (a.id === state.actionId ? ' active' : '');
    const commentBadge = a.openComments > 0 ? `<span class="badge badge-pin">${a.openComments} ✎</span>` : '';
    btn.innerHTML = `
      <div style="min-width:0;">
        <div class="list-item-title">${escapeHtml(a.name)}</div>
        <div class="list-item-meta">${a.frameCount} frames</div>
      </div>
      <div style="display:flex;gap:4px;">${commentBadge}</div>
    `;
    btn.addEventListener('click', () => {
      stopSequenceMode();
      selectAction(c.id, a.id);
    });
    list.appendChild(btn);
  });

  // Render Sequences
  const seqList = $('sequenceList');
  seqList.innerHTML = '';
  (c.sequences || []).forEach(seq => {
    const btn = document.createElement('button');
    const isRunning = state.seqQueue && state.seqQueue.join(',') === seq.steps.join(',');
    btn.className = 'list-item' + (isRunning ? ' active' : '');
    btn.innerHTML = `
      <div style="min-width:0;">
        <div class="list-item-title">▶ ${escapeHtml(seq.name)}</div>
        <div class="list-item-meta">${escapeHtml(seq.steps.join(' → '))}</div>
      </div>
    `;
    btn.addEventListener('click', () => startSequence(seq.steps));
    seqList.appendChild(btn);
  });
}

async function selectCharacter(charId, actionId) {
  state.charId = charId;
  renderCharacterList();
  renderCharCard();
  renderActionList();
  if (actionId) {
    await selectAction(charId, actionId);
  }
}

async function selectAction(charId, actionId, autoPlay = true) {
  state.charId = charId;
  state.actionId = actionId;
  const action = await api(`/api/characters/${charId}/actions/${actionId}`);
  state.action = action;
  state.frameIdx = 0;
  state.elapsedInFrame = 0;
  state.dir = 1;
  state.speed = Number(action.defaultSpeed) || 1.25;
  state.loopMode = action.loopMode || 'loop';
  state.playing = autoPlay && action.frames.length > 1;
  state.pendingPin = null;
  state.gaps = [];
  state.rifeFactor = 1;
  state.rifeSeq = null;
  state.rifePlayIdx = 0;
  state.undoStack = [];
  state.redoStack = [];
  state.lastUndoKey = null;
  updateRifePillUI();
  window.syncUndoButtons();
  setPinMode(false);

  configureCanvasSize(action.canvasW || 440, action.canvasH || 620);
  $('actionNameInput').value = action.name || actionId;
  $('speedSlider').value = state.speed;
  $('speedReadout').textContent = state.speed.toFixed(2) + '×';
  $('loopModeSelect').value = state.loopMode;
  $('btnPlay').textContent = state.playing ? 'Pause' : 'Afspil';

  renderActionList();
  await preloadFrames(charId, actionId, action.frames || []);
  renderFilmstrip();
  syncInspectorToFrame();
  renderComments();
  renderPromptSelects();
  populateStabilizeSelects();
  renderCanvasPins();
  updateHud();
  loadGapScores();
  const savedRife = Number(action.rifeExportFactor || 1);
  if (savedRife > 1 && state.system?.rife?.available) {
    setRifeFactor(savedRife, true);
  }
}

async function loadGapScores() {
  if (!state.charId || !state.actionId) return;
  try {
    const res = await api(`/api/characters/${state.charId}/actions/${state.actionId}/gaps`);
    state.gaps = res.gaps || [];
    renderFilmstrip();
  } catch (_) {}
}

function populateStabilizeSelects() {
  const frames = getActiveFrames();
  const sA = $('stabStartSel');
  const sB = $('stabEndSel');
  if (!sA || !sB) return;
  sA.innerHTML = '';
  sB.innerHTML = '';
  frames.forEach((f, idx) => {
    const txt = `${String(idx + 1).padStart(2, '0')} · ${f.label}`;
    sA.add(new Option(txt, String(idx)));
    sB.add(new Option(txt, String(idx)));
  });
  if (frames.length > 0) {
    sA.value = '0';
    sB.value = String(Math.min(2, frames.length - 1));
  }
}

async function startSequence(steps) {
  if (!steps || steps.length === 0) return;
  state.seqQueue = [...steps];
  state.seqPos = 0;
  $('btnStopSeq').style.display = 'inline-flex';
  await selectAction(state.charId, steps[0], true);
  toast(`Afspiller sekvens: ${steps.join(' → ')}`);
}

function stopSequenceMode() {
  state.seqQueue = null;
  state.seqPos = 0;
  $('btnStopSeq').style.display = 'none';
}

/* Filmstrip X-Sheet */
function renderFilmstrip() {
  const wrap = $('filmstrip');
  wrap.innerHTML = '';
  const frames = getActiveFrames();
  if (frames.length === 0) {
    wrap.innerHTML = `<div class="muted" style="padding:14px;">Ingen frames endnu — gå til fanen <strong>Nano Banana 3</strong> og træk din første strip ind!</div>`;
    return;
  }

  const comments = state.action.comments || [];
  const gapMap = new Map((state.gaps || []).map(g => [g.fromIdx, g]));

  frames.forEach((f, idx) => {
    const openCount = comments.filter(c => c.frameId === f.id && !c.resolved).length;
    const card = document.createElement('div');
    card.className = 'frame-card' + (idx === state.frameIdx ? ' active' : '') + (f.enabled === false ? ' disabled-frame' : '');
    const statusClass = f.status === 'approved' ? 'status-approved' : f.status === 'edit' ? 'status-edit' : 'status-draft';
    const src = `/api/characters/${state.charId}/actions/${state.actionId}/frames/${encodeURIComponent(f.file)}`;

    card.innerHTML = `
      <div class="frame-thumb-box checker-bg">
        <img src="${src}" alt="${escapeHtml(f.label)}" loading="lazy" />
        <span class="frame-num">${String(idx + 1).padStart(2, '0')}</span>
        <span class="frame-status-dot ${statusClass}" title="Status: ${f.status || 'draft'}"></span>
        ${openCount > 0 ? `<span class="frame-comment-pill">${openCount}</span>` : ''}
      </div>
      <div class="frame-card-label" title="${escapeHtml(f.label)}">${escapeHtml(f.label)}</div>
      <div class="frame-card-ms">${getFrameDuration(f)} ms</div>
    `;
    card.addEventListener('click', () => {
      state.playing = false;
      $('btnPlay').textContent = 'Afspil';
      jumpToFrame(idx);
    });
    wrap.appendChild(card);

    // '+' Insert-inbetweens button with Gap Detector badge & RIFE skip badge!
    if (idx < frames.length - 1) {
      const gap = document.createElement('button');
      const gInfo = gapMap.get(idx);
      const isSkip = !!f.skipInterpAfter;
      let cls = 'insert-gap-btn';
      if (gInfo && gInfo.level === 'high') cls += ' gap-high';
      else if (gInfo && gInfo.level === 'medium') cls += ' gap-med';
      if (isSkip) cls += ' gap-skip';
      gap.className = cls;

      if (gInfo && gInfo.level === 'high') {
        gap.innerHTML = `<span>+</span><span>${gInfo.score}%</span>${isSkip ? '<span>✂</span>' : ''}`;
        gap.title = `⚠ Stort bevægelsesspring (${gInfo.score}%, IoU ${gInfo.iou}) — klik for at generere ${gInfo.recommendedInbetweens} ekstra Nano Banana 3-mellemframes mellem frame ${idx + 1} og ${idx + 2}`;
      } else if (gInfo && gInfo.level === 'medium') {
        gap.innerHTML = `<span>+</span><span>${gInfo.score}%</span>${isSkip ? '<span>✂</span>' : ''}`;
        gap.title = `Mellemstort spring (${gInfo.score}%) — klik for at indsætte mellemframes mellem frame ${idx + 1} og ${idx + 2}`;
      } else {
        gap.innerHTML = isSkip ? `<span>+</span><span>✂</span>` : `+`;
        gap.title = `Indsæt ekstra mellemframes mellem frame ${idx + 1} og ${idx + 2}${isSkip ? ' (RIFE sprunget over)' : ''}`;
      }
      gap.addEventListener('click', e => {
        e.stopPropagation();
        openInbetweenBuilder(idx, idx + 1);
      });
      wrap.appendChild(gap);
    }
  });
}

function highlightActiveFilmstripCard() {
  const cards = $('filmstrip').querySelectorAll('.frame-card');
  cards.forEach((c, idx) => c.classList.toggle('active', idx === state.frameIdx));
}

function jumpToFrame(idx) {
  const frames = getActiveFrames();
  if (!frames.length) return;
  state.frameIdx = Math.max(0, Math.min(frames.length - 1, idx));
  state.elapsedInFrame = 0;
  highlightActiveFilmstripCard();
  syncInspectorToFrame();
  renderCanvasPins();
  renderComments();
  updateHud();
}

/* Frame Inspector Sync */
function syncInspectorToFrame() {
  const frames = getActiveFrames();
  const f = frames[state.frameIdx];
  if (!f) return;

  $('reviewFrameTag').textContent = `Frame ${String(state.frameIdx + 1).padStart(2, '0')} · ${f.label}`;
  document.querySelectorAll('.status-btn').forEach(btn => {
    const active = (f.status || 'draft') === btn.dataset.status;
    btn.style.borderColor = active ? 'var(--accent)' : '';
    btn.style.background = active ? 'var(--accent-soft)' : '';
  });

  $('fLabelInput').value = f.label || '';
  $('fNoteInput').value = f.note || '';
  $('fDurSlider').value = f.durationMs || 100;
  $('fDurReadout').textContent = `${f.durationMs || 100} ms`;
  $('fEnabledCheck').checked = f.enabled !== false;
  $('fHoldCheck').checked = !!f.isHold;
  if ($('fSkipInterpCheck')) $('fSkipInterpCheck').checked = !!f.skipInterpAfter;

  $('fOxSlider').value = f.offsetX || 0;
  $('fOxReadout').textContent = `${f.offsetX || 0} px`;
  $('fOySlider').value = f.offsetY || 0;
  $('fOyReadout').textContent = `${f.offsetY || 0} px`;
  $('fScaleSlider').value = f.scale || 1.0;
  $('fScaleReadout').textContent = `${Math.round((f.scale || 1.0) * 100)}%`;
  $('fRotSlider').value = f.rotation || 0;
  $('fRotReadout').textContent = `${Number(f.rotation || 0).toFixed(1)}°`;
}

/* Director's Comments & Canvas Pins */
function setPinMode(on) {
  state.pinMode = on;
  $('canvasFrame').classList.toggle('pin-mode', on);
  $('pinBanner').classList.toggle('hidden', !on);
  $('btnPinMode').classList.toggle('btn-pin-active', on);
  if (on) {
    state.playing = false;
    $('btnPlay').textContent = 'Afspil';
    switchTab('review');
  }
}

function renderCanvasPins() {
  const layer = $('pinLayer');
  layer.innerHTML = '';
  if (!state.opts.pins || !state.action) return;
  const f = getActiveFrames()[state.frameIdx];
  if (!f) return;

  const allComments = state.action.comments || [];
  allComments.forEach((c, globalIdx) => {
    if (c.frameId !== f.id || !c.pin) return;
    const pin = document.createElement('button');
    pin.className = 'canvas-pin' + (c.resolved ? ' resolved' : '') + (c.id === state.selectedCommentId ? ' selected' : '');
    pin.style.left = `${c.pin.x * 100}%`;
    pin.style.top = `${c.pin.y * 100}%`;
    pin.textContent = String(globalIdx + 1);
    pin.title = c.text;
    pin.addEventListener('click', e => {
      e.stopPropagation();
      state.selectedCommentId = c.id;
      switchTab('review');
      renderCanvasPins();
      renderComments();
    });
    layer.appendChild(pin);
  });

  if (state.pendingPin) {
    const pin = document.createElement('div');
    pin.className = 'canvas-pin selected';
    pin.style.left = `${state.pendingPin.x * 100}%`;
    pin.style.top = `${state.pendingPin.y * 100}%`;
    pin.textContent = '+';
    layer.appendChild(pin);
  }
}

function renderComments() {
  const list = $('commentsList');
  list.innerHTML = '';
  if (!state.action) return;
  const all = state.action.comments || [];
  const curFrame = getActiveFrames()[state.frameIdx];
  $('commentCount').textContent = String(all.length);

  const filtered = all.map((c, idx) => ({ c, num: idx + 1 })).filter(({ c }) => {
    if (state.commentFilter === 'frame') return curFrame && c.frameId === curFrame.id;
    if (state.commentFilter === 'open') return !c.resolved;
    return true;
  });

  if (filtered.length === 0) {
    list.innerHTML = `<div class="small-muted" style="padding:8px 2px;">Ingen kommentarer i dette filter. Klik <strong>✎ Kommentér på billede</strong> for at sætte en nål direkte på figuren.</div>`;
    return;
  }

  filtered.forEach(({ c, num }) => {
    const fIdx = getActiveFrames().findIndex(x => x.id === c.frameId);
    const fLabel = fIdx >= 0 ? `Fr ${String(fIdx + 1).padStart(2, '0')} · ${getActiveFrames()[fIdx].label}` : c.frameId;
    const card = document.createElement('div');
    card.className = 'comment-card' + (c.resolved ? ' resolved' : '');
    if (c.id === state.selectedCommentId) card.style.borderColor = 'var(--accent)';

    card.innerHTML = `
      <div class="comment-head">
        <span class="badge ${c.resolved ? 'badge-ok' : 'badge-pin'}">#${num} ${c.pin ? '📍' : '💬'} ${escapeHtml(fLabel)}</span>
        <span class="small-muted">${c.resolved ? 'Løst ✓' : 'Åben'}</span>
      </div>
      <div style="font-size:12.5px;line-height:1.45;">${escapeHtml(c.text)}</div>
      <div class="comment-actions">
        <button class="btn btn-xs act-toggle">${c.resolved ? 'Genåbn' : '✓ Markér løst'}</button>
        <button class="btn btn-xs act-prompt">→ Ret med NB3</button>
        <button class="btn btn-xs act-del" style="margin-left:auto;color:#f49b87;">Slet</button>
      </div>
    `;

    card.addEventListener('click', () => {
      state.selectedCommentId = c.id;
      if (fIdx >= 0) {
        state.playing = false;
        $('btnPlay').textContent = 'Afspil';
        jumpToFrame(fIdx);
      }
    });

    card.querySelector('.act-toggle').addEventListener('click', e => {
      e.stopPropagation();
      pushCharUndo();
      c.resolved = !c.resolved;
      renderComments();
      renderCanvasPins();
      renderFilmstrip();
      scheduleSave();
    });

    card.querySelector('.act-prompt').addEventListener('click', e => {
      e.stopPropagation();
      if (fIdx >= 0) jumpToFrame(fIdx);
      openRevisionPrompt(fIdx >= 0 ? fIdx : state.frameIdx);
    });

    card.querySelector('.act-del').addEventListener('click', e => {
      e.stopPropagation();
      pushCharUndo();
      state.action.comments = state.action.comments.filter(x => x.id !== c.id);
      renderComments();
      renderCanvasPins();
      renderFilmstrip();
      scheduleSave();
    });

    list.appendChild(card);
  });
}

/* Nano Banana 3 Prompt Studio & Importer */
function renderPromptSelects() {
  const frames = getActiveFrames();
  const selA = $('promptFrameA');
  const selB = $('promptFrameB');
  selA.innerHTML = '';
  selB.innerHTML = '';
  frames.forEach((f, idx) => {
    const txt = `${String(idx + 1).padStart(2, '0')} · ${f.label}`;
    selA.add(new Option(txt, String(idx)));
    selB.add(new Option(txt, String(idx)));
  });
  selA.value = String(Math.min(state.frameIdx, Math.max(0, frames.length - 1)));
  selB.value = String(Math.min(state.frameIdx + 1, Math.max(0, frames.length - 1)));
}

function openInbetweenBuilder(idxA, idxB) {
  switchTab('nb3');
  $('promptModeSelect').value = 'inbetweens';
  $('promptBridgeRow').style.display = 'grid';
  $('promptFrameA').value = String(idxA);
  $('promptFrameB').value = String(idxB);
  $('importModeSelect').value = 'insert_after';
  jumpToFrame(idxA);
  buildPromptPackUI();
}

function openRevisionPrompt(frameIdx) {
  switchTab('nb3');
  $('promptModeSelect').value = 'revision';
  $('promptBridgeRow').style.display = 'grid';
  $('promptFrameA').value = String(frameIdx);
  $('importModeSelect').value = 'replace';
  buildPromptPackUI();
}

async function buildPromptPackUI() {
  if (!state.charId || !state.actionId) return;
  try {
    const mode = $('promptModeSelect').value;
    const frameAIdx = parseInt($('promptFrameA').value || '0', 10);
    const frameBIdx = parseInt($('promptFrameB').value || '0', 10);
    const pack = await api(`/api/characters/${state.charId}/actions/${state.actionId}/prompt-pack`, {
      method: 'POST',
      body: JSON.stringify({
        mode,
        frameAIdx,
        frameBIdx,
        count: mode === 'inbetweens' ? 2 : 4,
        direction: $('promptDirectionInput').value,
        transparentNative: $('promptTransCheck').checked,
        allowCostumeChange: $('promptCostumeSwapCheck')?.checked || false,
      }),
    });
    $('promptPackResult').style.display = 'flex';
    $('promptPackTitle').textContent = pack.title;
    $('promptPackRatio').textContent = pack.aspectRatio || '16:9';
    $('promptPackGuide').textContent = pack.instructionsDa;
    $('promptPackText').textContent = pack.prompt;

    const anchorsEl = $('promptAnchors');
    anchorsEl.innerHTML = '';
    (pack.anchors || []).forEach(a => {
      const link = document.createElement('a');
      link.className = 'btn btn-xs';
      link.href = `/api/characters/${state.charId}/actions/${state.actionId}/anchor/${encodeURIComponent(a.id)}`;
      link.download = `${state.charId}_${a.id}_anchor.png`;
      link.textContent = `⬇ ${a.label}`;
      anchorsEl.appendChild(link);
    });
  } catch (e) {
    toast('Kunne ikke bygge prompt: ' + e.message);
  }
}

async function handleStripUpload(file) {
  if (!file || !state.charId || !state.actionId) return;
  toast('Behandler strip med CAPS-alpha & peg-bar...');
  const dataUrl = await fileToDataUrl(file);
  try {
    const res = await api(`/api/characters/${state.charId}/actions/${state.actionId}/import-strip`, {
      method: 'POST',
      body: JSON.stringify({
        imageDataUrl: dataUrl,
        expectedCount: parseInt($('importCountSelect').value, 10),
        insertMode: $('importModeSelect').value,
        targetIdx: state.frameIdx,
        labelPrefix: file.name.replace(/\.[^.]+$/, '').slice(0, 18),
      }),
    });
    state.action = res.action;
    await preloadFrames(state.charId, state.actionId, state.action.frames);
    renderFilmstrip();
    renderPromptSelects();
    refreshSidebarMeta();
    toast(`Tilføjede ${res.addedCount} fritlagte frame${res.addedCount === 1 ? '' : 's'}!`);
  } catch (e) {
    toast('Import fejl: ' + e.message);
  }
}

/* Canvas Rendering Engine */
function drawBackground(c, w, h, transparentExport = false) {
  c.clearRect(0, 0, w, h);
  if (transparentExport) return;
  if (state.bgMode === 'checker') {
    const sq = 18;
    for (let y = 0; y < h; y += sq) {
      for (let x = 0; x < w; x += sq) {
        c.fillStyle = ((x / sq + y / sq) % 2 === 0) ? '#e2e8f0' : '#cbd5e1';
        c.fillRect(x, y, sq, sq);
      }
    }
  } else if (state.bgMode === 'black') {
    c.fillStyle = '#0c0e14';
    c.fillRect(0, 0, w, h);
  } else if (state.bgMode === 'navy') {
    const grad = c.createRadialGradient(w * 0.48, h * 0.44, 30, w * 0.5, h * 0.5, h * 0.65);
    grad.addColorStop(0, '#1e3354');
    grad.addColorStop(1, '#0d1727');
    c.fillStyle = grad;
    c.fillRect(0, 0, w, h);
  } else if (state.bgMode === 'paper') {
    c.fillStyle = '#f5efe4';
    c.fillRect(0, 0, w, h);
  } else {
    c.fillStyle = '#ffffff';
    c.fillRect(0, 0, w, h);
  }
}

function drawFrameTransformed(c, img, f, W, H, groundY, breathScaleY = 1, breathScaleX = 1) {
  const ox = Number(f.offsetX || 0);
  const oy = Number(f.offsetY || 0);
  const sc = Number(f.scale || 1.0);
  const rot = (Number(f.rotation || 0) * Math.PI) / 180;

  c.save();
  c.translate(W * 0.5 + ox, groundY + oy);
  c.rotate(rot);
  c.scale(sc * breathScaleX, sc * breathScaleY);
  c.translate(-W * 0.5, -groundY);
  c.drawImage(img, 0, 0, W, H);
  c.restore();
}

function drawOnionFrame(idx, color, alpha, W, H, groundY) {
  const frames = getActiveFrames();
  if (idx < 0 || idx >= frames.length) return;
  const f = frames[idx];
  const img = getFrameImg(f);
  if (!img) return;
  tintCtx.clearRect(0, 0, W, H);
  tintCtx.globalCompositeOperation = 'source-over';
  drawFrameTransformed(tintCtx, img, f, W, H, groundY);
  tintCtx.globalCompositeOperation = 'source-atop';
  tintCtx.fillStyle = color;
  tintCtx.fillRect(0, 0, W, H);
  tintCtx.globalCompositeOperation = 'source-over';
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.drawImage(tintCanvas, 0, 0);
  ctx.restore();
}

function getDisplayFrameAndImg() {
  const frames = getActiveFrames();
  if (state.rifeFactor > 1 && state.rifeSeq && state.rifeSeq.frames && state.rifeSeq.frames.length && state.playing) {
    const rf = state.rifeSeq.frames[state.rifePlayIdx % state.rifeSeq.frames.length];
    const img = rf.isInterpolated
      ? state.rifeImages.get(`${state.charId}/${state.actionId}/${rf.rifeFile}`)
      : getFrameImg(rf);
    if (img) return { f: rf, img, isRife: true };
  }
  const f = frames[state.frameIdx];
  return { f, img: getFrameImg(f), isRife: false };
}

function renderStage(targetCtx = ctx, transparentExport = false) {
  const W = state.action?.canvasW || 440;
  const H = state.action?.canvasH || 620;
  const groundY = state.action?.groundY || 592;
  drawBackground(targetCtx, W, H, transparentExport);

  const frames = getActiveFrames();
  const { f, img } = getDisplayFrameAndImg();
  if (!f || !img) return;

  // Floor contact shadow (subtle)
  if (!transparentExport && state.bgMode !== 'checker') {
    const isDark = state.bgMode === 'black' || state.bgMode === 'navy';
    const sg = targetCtx.createRadialGradient(W * 0.5, groundY + 3, 10, W * 0.5, groundY + 3, 98);
    sg.addColorStop(0, isDark ? 'rgba(0,0,0,0.46)' : 'rgba(30,24,18,0.16)');
    sg.addColorStop(1, 'rgba(0,0,0,0)');
    targetCtx.fillStyle = sg;
    targetCtx.beginPath();
    targetCtx.ellipse(W * 0.5, groundY + 3, 98, 14, 0, 0, Math.PI * 2);
    targetCtx.fill();
  }

  // Peg-bar registration guides
  if (!transparentExport && state.opts.pegbar) {
    targetCtx.save();
    targetCtx.strokeStyle = 'rgba(229, 154, 56, 0.8)';
    targetCtx.lineWidth = 1.2;
    targetCtx.setLineDash([6, 4]);
    targetCtx.beginPath();
    targetCtx.moveTo(16, groundY);
    targetCtx.lineTo(W - 16, groundY);
    targetCtx.stroke();
    targetCtx.strokeStyle = 'rgba(173, 165, 152, 0.45)';
    targetCtx.beginPath();
    targetCtx.moveTo(W * 0.5, 16);
    targetCtx.lineTo(W * 0.5, H - 16);
    targetCtx.stroke();
    targetCtx.restore();
  }

  // Onion skinning
  if (!transparentExport && state.opts.onion) {
    drawOnionFrame(state.frameIdx - 1, '#38bdf8', 0.30, W, H, groundY);
    drawOnionFrame(state.frameIdx + 1, '#34d399', 0.22, W, H, groundY);
  }

  // Dynamic lantern/prop glow
  if (state.opts.glow && f.glowAnchor) {
    const gx = f.glowAnchor.x + Number(f.offsetX || 0);
    const gy = f.glowAnchor.y + Number(f.offsetY || 0);
    const flicker = 0.92 + 0.08 * Math.sin(state.globalTime * 0.011) * Math.cos(state.globalTime * 0.007);
    const radius = (gy < H * 0.52 ? 124 : 88) * flicker;
    const isDark = !transparentExport && (state.bgMode === 'black' || state.bgMode === 'navy');
    const peak = transparentExport ? 0.32 : isDark ? 0.52 : 0.24;
    const g = targetCtx.createRadialGradient(gx, gy, 4, gx, gy, radius);
    g.addColorStop(0, `rgba(255, 224, 120, ${peak})`);
    g.addColorStop(0.45, `rgba(255, 182, 64, ${peak * 0.42})`);
    g.addColorStop(1, 'rgba(255, 160, 40, 0)');
    targetCtx.save();
    targetCtx.globalCompositeOperation = transparentExport ? 'source-over' : 'screen';
    targetCtx.fillStyle = g;
    targetCtx.beginPath();
    targetCtx.arc(gx, gy, radius, 0, Math.PI * 2);
    targetCtx.fill();
    targetCtx.restore();
  }

  // Living breath during holds (volume-preserving)
  let bY = 1, bX = 1;
  if (state.opts.breath && f.isHold) {
    const wv = Math.sin(state.globalTime * 0.0033);
    bY = 1 + 0.0055 * wv;
    bX = 1 - 0.0028 * wv;
  }
  drawFrameTransformed(targetCtx, img, f, W, H, groundY, bY, bX);

  // Motion Arc spline
  if (!transparentExport && state.opts.arc) {
    const pts = frames.map((mf, i) => mf.glowAnchor ? { x: mf.glowAnchor.x + Number(mf.offsetX || 0), y: mf.glowAnchor.y + Number(mf.offsetY || 0), i } : null).filter(Boolean);
    if (pts.length > 1) {
      targetCtx.save();
      targetCtx.strokeStyle = 'rgba(229, 154, 56, 0.85)';
      targetCtx.lineWidth = 2;
      targetCtx.beginPath();
      pts.forEach((p, idx) => idx === 0 ? targetCtx.moveTo(p.x, p.y) : targetCtx.lineTo(p.x, p.y));
      targetCtx.stroke();
      pts.forEach(p => {
        targetCtx.beginPath();
        const active = p.i === state.frameIdx;
        targetCtx.arc(p.x, p.y, active ? 6 : 3.5, 0, Math.PI * 2);
        targetCtx.fillStyle = active ? '#e59a38' : '#fef3c7';
        targetCtx.fill();
        targetCtx.strokeStyle = '#451a03';
        targetCtx.lineWidth = 1.2;
        targetCtx.stroke();
      });
      targetCtx.restore();
    }
  }
}

function updateHud() {
  const frames = getActiveFrames();
  const f = frames[state.frameIdx];
  if (!f) {
    $('hudFrame').textContent = 'Ingen frames';
    $('hudTime').textContent = '0.00s';
    return;
  }
  const rifeTag = state.rifeFactor > 1 && state.rifeSeq ? ` · RIFE ${state.rifeFactor}×` : '';
  $('hudFrame').textContent = `${String(state.frameIdx + 1).padStart(2, '0')}/${frames.length} · ${f.label}${rifeTag}`;
  const total = frames.reduce((s, x) => s + (x.enabled === false ? 0 : getFrameDuration(x)), 0) / state.speed;
  let cur = 0;
  for (let i = 0; i < state.frameIdx; i++) {
    if (frames[i].enabled !== false) cur += getFrameDuration(frames[i]);
  }
  cur = (cur + state.elapsedInFrame) / state.speed;
  $('hudTime').textContent = `${(cur / 1000).toFixed(2)}s / ${(total / 1000).toFixed(2)}s`;
}

let lastTs = 0;
function loop(ts) {
  if (!lastTs) lastTs = ts;
  const dt = Math.min(ts - lastTs, 64);
  lastTs = ts;
  state.globalTime += dt;

  const frames = getActiveFrames();
  if (state.playing && frames.length > 1) {
    if (state.rifeFactor > 1 && state.rifeSeq && state.rifeSeq.frames && state.rifeSeq.frames.length > 1) {
      const rframes = state.rifeSeq.frames;
      state.elapsedInFrame += dt * state.speed;
      const rcur = rframes[state.rifePlayIdx % rframes.length];
      const dur = Number(rcur.durationMs) || 42;
      if (state.elapsedInFrame >= dur) {
        state.elapsedInFrame -= dur;
        state.rifePlayIdx = (state.rifePlayIdx + 1) % rframes.length;
        const nextR = rframes[state.rifePlayIdx];
        if (nextR && typeof nextR.sourceIdx === 'number') {
          state.frameIdx = Math.min(frames.length - 1, nextR.sourceIdx);
          highlightActiveFilmstripCard();
        }
      }
    } else {
      state.elapsedInFrame += dt * state.speed;
      const curFrame = frames[state.frameIdx];
      const dur = getFrameDuration(curFrame);
      if (state.elapsedInFrame >= dur) {
        state.elapsedInFrame -= dur;
        advancePlayback();
      }
    }
    updateHud();
  }
  renderStage(ctx, false);
  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);

function advancePlayback() {
  const frames = getActiveFrames();
  const enabledIdx = frames.map((f, i) => (f.enabled !== false ? i : -1)).filter(i => i >= 0);
  if (enabledIdx.length === 0) return;

  let pos = enabledIdx.indexOf(state.frameIdx);
  if (pos === -1) pos = 0;

  if (state.seqQueue && state.seqQueue.length > 0) {
    if (pos + 1 >= enabledIdx.length) {
      state.seqPos = (state.seqPos + 1) % state.seqQueue.length;
      selectAction(state.charId, state.seqQueue[state.seqPos], true);
      return;
    }
    state.frameIdx = enabledIdx[pos + 1];
  } else if (state.loopMode === 'loop') {
    state.frameIdx = enabledIdx[(pos + 1) % enabledIdx.length];
  } else if (state.loopMode === 'once') {
    if (pos + 1 >= enabledIdx.length) {
      state.playing = false;
      $('btnPlay').textContent = 'Afspil';
      return;
    }
    state.frameIdx = enabledIdx[pos + 1];
  } else if (state.loopMode === 'pingpong') {
    let nextPos = pos + state.dir;
    if (nextPos >= enabledIdx.length) { state.dir = -1; nextPos = Math.max(0, enabledIdx.length - 2); }
    else if (nextPos < 0) { state.dir = 1; nextPos = Math.min(enabledIdx.length - 1, 1); }
    state.frameIdx = enabledIdx[nextPos];
  }

  highlightActiveFilmstripCard();
  syncInspectorToFrame();
  renderCanvasPins();
}

/* UI Event Wiring */
function switchTab(tabName) {
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tabName));
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.toggle('active', p.id === `tab-${tabName}`));
}

document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => switchTab(b.dataset.tab)));
$('btnQuickExport').addEventListener('click', () => switchTab('export'));

$('btnPlay').addEventListener('click', () => {
  state.playing = !state.playing;
  if (state.playing && state.loopMode === 'once' && state.frameIdx >= getActiveFrames().length - 1) {
    state.frameIdx = 0;
    state.elapsedInFrame = 0;
  }
  $('btnPlay').textContent = state.playing ? 'Pause' : 'Afspil';
});

$('btnPrev').addEventListener('click', () => {
  state.playing = false;
  $('btnPlay').textContent = 'Afspil';
  const len = getActiveFrames().length;
  if (len) jumpToFrame((state.frameIdx - 1 + len) % len);
});

$('btnNext').addEventListener('click', () => {
  state.playing = false;
  $('btnPlay').textContent = 'Afspil';
  const len = getActiveFrames().length;
  if (len) jumpToFrame((state.frameIdx + 1) % len);
});

$('btnStopSeq').addEventListener('click', () => {
  stopSequenceMode();
  renderActionList();
});

$('speedSlider').addEventListener('input', e => {
  pushCharUndo('speed');
  state.speed = parseFloat(e.target.value);
  $('speedReadout').textContent = state.speed.toFixed(2) + '×';
  updateHud();
  scheduleSave();
});

$('loopModeSelect').addEventListener('change', e => {
  pushCharUndo();
  state.loopMode = e.target.value;
  state.dir = 1;
  scheduleSave();
});

$('timingPresetSelect').addEventListener('change', e => {
  state.timingPreset = e.target.value;
  renderFilmstrip();
  updateHud();
});

document.querySelectorAll('.bg-chip').forEach(btn => {
  btn.addEventListener('click', () => {
    state.bgMode = btn.dataset.bg;
    document.querySelectorAll('.bg-chip').forEach(b => b.classList.toggle('active', b === btn));
  });
});

$('optGlow').addEventListener('change', e => { state.opts.glow = e.target.checked; scheduleSave(); });
$('optBreath').addEventListener('change', e => state.opts.breath = e.target.checked);
$('optOnion').addEventListener('change', e => state.opts.onion = e.target.checked);
$('optArc').addEventListener('change', e => state.opts.arc = e.target.checked);
$('optPegbar').addEventListener('change', e => state.opts.pegbar = e.target.checked);
$('optPins').addEventListener('change', e => { state.opts.pins = e.target.checked; renderCanvasPins(); });

$('actionNameInput').addEventListener('input', e => {
  if (typeof sceneState !== 'undefined' && sceneState.active) return;
  if (typeof filmState !== 'undefined' && filmState.active) return;
  if (state.action) { pushCharUndo('action_name'); state.action.name = e.target.value; scheduleSave(); }
});

// Canvas pin placement
$('btnPinMode').addEventListener('click', () => setPinMode(!state.pinMode));
$('btnInlinePin').addEventListener('click', () => setPinMode(!state.pinMode));

$('canvasFrame').addEventListener('click', e => {
  if (!state.pinMode) return;
  const rect = $('canvasFrame').getBoundingClientRect();
  const x = Math.max(0.03, Math.min(0.97, (e.clientX - rect.left) / rect.width));
  const y = Math.max(0.03, Math.min(0.97, (e.clientY - rect.top) / rect.height));
  state.pendingPin = { x: Number(x.toFixed(3)), y: Number(y.toFixed(3)) };
  setPinMode(false);
  renderCanvasPins();
  const info = $('pendingPinInfo');
  info.style.display = 'block';
  info.textContent = `📍 Nål sat ved (${Math.round(x * 100)}%, ${Math.round(y * 100)}%) — skriv din kommentar og gem!`;
  $('commentInput').focus();
});

// Review status buttons
document.querySelectorAll('.status-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    const f = getActiveFrames()[state.frameIdx];
    if (!f) return;
    pushCharUndo();
    f.status = btn.dataset.status;
    syncInspectorToFrame();
    renderFilmstrip();
    scheduleSave();
  });
});

// Add comment
$('btnAddComment').addEventListener('click', () => {
  const f = getActiveFrames()[state.frameIdx];
  const text = $('commentInput').value.trim();
  if (!f || !text) { toast('Skriv en kommentar først.'); return; }
  pushCharUndo();
  state.action.comments = state.action.comments || [];
  const item = {
    id: 'c_' + Date.now(),
    frameId: f.id,
    text,
    pin: state.pendingPin || null,
    resolved: false,
    createdAt: Math.floor(Date.now() / 1000),
  };
  state.action.comments.push(item);
  if (f.status !== 'approved') f.status = 'edit';
  state.pendingPin = null;
  state.selectedCommentId = item.id;
  $('commentInput').value = '';
  $('pendingPinInfo').style.display = 'none';
  renderComments();
  renderCanvasPins();
  renderFilmstrip();
  syncInspectorToFrame();
  scheduleSave();
  toast('Kommentar gemt på framen ✓');
});

$('commentFilter').addEventListener('change', e => {
  state.commentFilter = e.target.value;
  renderComments();
});

$('btnCommentsToPrompt').addEventListener('click', () => openRevisionPrompt(state.frameIdx));

// Frame inspector edits
function bindFrameEdit(id, key, parseFn, readoutId, fmtFn, redrawStrip = false) {
  $(id).addEventListener('input', e => {
    const f = getActiveFrames()[state.frameIdx];
    if (!f) return;
    pushCharUndo(`frame_${state.frameIdx}_${key}`);
    const val = parseFn(e.target);
    f[key] = val;
    if (readoutId) $(readoutId).textContent = fmtFn(val);
    if (redrawStrip) renderFilmstrip();
    updateHud();
    scheduleSave();
  });
}

bindFrameEdit('fLabelInput', 'label', el => el.value, null, null, true);
bindFrameEdit('fNoteInput', 'note', el => el.value);
bindFrameEdit('fDurSlider', 'durationMs', el => parseInt(el.value, 10), 'fDurReadout', v => `${v} ms`, true);
bindFrameEdit('fEnabledCheck', 'enabled', el => el.checked, null, null, true);
bindFrameEdit('fHoldCheck', 'isHold', el => el.checked);
bindFrameEdit('fOxSlider', 'offsetX', el => parseInt(el.value, 10), 'fOxReadout', v => `${v} px`);
bindFrameEdit('fOySlider', 'offsetY', el => parseInt(el.value, 10), 'fOyReadout', v => `${v} px`);
bindFrameEdit('fScaleSlider', 'scale', el => parseFloat(el.value), 'fScaleReadout', v => `${Math.round(v * 100)}%`);
bindFrameEdit('fRotSlider', 'rotation', el => parseFloat(el.value), 'fRotReadout', v => `${v.toFixed(1)}°`);

$('btnResetTransform').addEventListener('click', () => {
  const f = getActiveFrames()[state.frameIdx];
  if (!f) return;
  pushCharUndo();
  f.offsetX = 0; f.offsetY = 0; f.scale = 1.0; f.rotation = 0;
  syncInspectorToFrame();
  scheduleSave();
});

$('btnMoveLeft').addEventListener('click', () => {
  const frames = getActiveFrames();
  if (state.frameIdx <= 0) return;
  pushCharUndo();
  [frames[state.frameIdx - 1], frames[state.frameIdx]] = [frames[state.frameIdx], frames[state.frameIdx - 1]];
  state.frameIdx--;
  renderFilmstrip();
  renderPromptSelects();
  scheduleSave();
});

$('btnMoveRight').addEventListener('click', () => {
  const frames = getActiveFrames();
  if (state.frameIdx >= frames.length - 1) return;
  pushCharUndo();
  [frames[state.frameIdx + 1], frames[state.frameIdx]] = [frames[state.frameIdx], frames[state.frameIdx + 1]];
  state.frameIdx++;
  renderFilmstrip();
  renderPromptSelects();
  scheduleSave();
});

$('btnDupFrame').addEventListener('click', () => {
  const frames = getActiveFrames();
  const f = frames[state.frameIdx];
  if (!f) return;
  pushCharUndo();
  const copy = { ...f, id: f.id + '_dup_' + (Date.now() % 10000), label: f.label + ' (kopi)' };
  frames.splice(state.frameIdx + 1, 0, copy);
  state.frameIdx++;
  renderFilmstrip();
  renderPromptSelects();
  syncInspectorToFrame();
  scheduleSave();
  toast('Frame duplikeret');
});

$('btnDelFrame').addEventListener('click', () => {
  const frames = getActiveFrames();
  if (frames.length <= 1) { toast('En handling skal have mindst 1 frame.'); return; }
  pushCharUndo();
  frames.splice(state.frameIdx, 1);
  state.frameIdx = Math.min(state.frameIdx, frames.length - 1);
  renderFilmstrip();
  renderPromptSelects();
  syncInspectorToFrame();
  scheduleSave();
  toast('Frame slettet');
});

// Nano Banana 3 dropzone & prompt builder
const dz = $('stripDropzone');
const fi = $('stripFileInput');
dz.addEventListener('click', () => fi.click());
fi.addEventListener('change', e => { if (e.target.files[0]) handleStripUpload(e.target.files[0]); fi.value = ''; });
dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('dragover'); });
dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
dz.addEventListener('drop', e => {
  e.preventDefault();
  dz.classList.remove('dragover');
  if (e.dataTransfer.files[0]) handleStripUpload(e.dataTransfer.files[0]);
});

$('promptModeSelect').addEventListener('change', e => {
  $('promptBridgeRow').style.display = e.target.value === 'character_sheet' ? 'none' : 'grid';
});
$('btnBuildPrompt').addEventListener('click', buildPromptPackUI);
$('btnCopyPrompt').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('promptPackText').textContent);
    toast('Nano Banana 3-prompt kopieret ✓');
  } catch (_) {
    toast('Markér teksten og tryk Cmd+C');
  }
});

// Exports (automatically honor active RIFE 2x/4x when #expUseRifeCheck is checked!)
function downloadUrl(fmt) {
  if (!state.charId || !state.actionId) return;
  const useRife = $('expUseRifeCheck')?.checked !== false ? '1' : '0';
  window.location.href = `/api/characters/${state.charId}/actions/${state.actionId}/export/${fmt}?rife=${useRife}`;
}

$('expWebHtml').addEventListener('click', () => downloadUrl('web-component.html'));
$('expPngZip').addEventListener('click', () => downloadUrl('frames.zip'));
$('expSpritePng').addEventListener('click', () => downloadUrl('spritesheet.png'));
$('expAtlasJson').addEventListener('click', () => downloadUrl('atlas.json'));
$('expProres').addEventListener('click', () => {
  if (!state.system?.ffmpeg) {
    toast('Installér ffmpeg gratis på Mac: brew install ffmpeg');
    return;
  }
  downloadUrl('prores4444.mov');
});

// Browser-native Transparent WebM Recorder (honors active RIFE 2x/4x!)
$('expWebm').addEventListener('click', async () => {
  const frames = getActiveFrames().filter(f => f.enabled !== false);
  if (!frames.length || typeof MediaRecorder === 'undefined') {
    toast('WebM-optagelse understøttes ikke i denne browser.');
    return;
  }
  const useRife = $('expUseRifeCheck')?.checked !== false && state.rifeFactor > 1 && state.rifeSeq && state.rifeSeq.frames?.length;
  const W = state.action.canvasW || 440;
  const H = state.action.canvasH || 620;
  const expCanvas = document.createElement('canvas');
  expCanvas.width = W;
  expCanvas.height = H;
  const expCtx = expCanvas.getContext('2d');
  const mime = MediaRecorder.isTypeSupported('video/webm;codecs=vp9') ? 'video/webm;codecs=vp9' : 'video/webm';
  const recorder = new MediaRecorder(expCanvas.captureStream(30), { mimeType: mime, videoBitsPerSecond: 6_000_000 });
  const chunks = [];
  recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
  recorder.onstop = () => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(chunks, { type: mime }));
    a.download = `${state.charId}_${state.actionId}${useRife ? `_rife${state.rifeFactor}x` : ''}_transparent.webm`;
    a.click();
    toast(`Transparent WebM${useRife ? ` (RIFE ${state.rifeFactor}×)` : ''} klar ✓`);
  };

  toast(`Optager transparent WebM${useRife ? ` med RIFE ${state.rifeFactor}×` : ''}...`);
  const savedIdx = state.frameIdx;
  const savedRifeIdx = state.rifePlayIdx;
  const savedPlay = state.playing;
  recorder.start();
  if (useRife) {
    state.playing = true; // tells getDisplayFrameAndImg to draw active RIFE frame
    for (let i = 0; i < state.rifeSeq.frames.length; i++) {
      state.rifePlayIdx = i;
      const dur = (Number(state.rifeSeq.frames[i].durationMs) || 42) / state.speed;
      const steps = Math.max(1, Math.round(dur / 33.3));
      for (let s = 0; s < steps; s++) {
        state.globalTime += 33.3;
        renderStage(expCtx, true);
        await new Promise(r => setTimeout(r, 33));
      }
    }
  } else {
    state.playing = false;
    for (let i = 0; i < getActiveFrames().length; i++) {
      if (getActiveFrames()[i].enabled === false) continue;
      state.frameIdx = i;
      const dur = getFrameDuration(getActiveFrames()[i]) / state.speed;
      const steps = Math.max(1, Math.round(dur / 33.3));
      for (let s = 0; s < steps; s++) {
        state.globalTime += 33.3;
        renderStage(expCtx, true);
        await new Promise(r => setTimeout(r, 33));
      }
    }
  }
  recorder.stop();
  state.frameIdx = savedIdx;
  state.rifePlayIdx = savedRifeIdx;
  state.playing = savedPlay;
});

// Modals: New Character & New Action
function toggleCharModal(show) {
  $('charModal').classList.toggle('hidden', !show);
}
$('btnNewChar').addEventListener('click', () => toggleCharModal(true));
$('btnCloseCharModal').addEventListener('click', () => toggleCharModal(false));
$('btnCancelChar').addEventListener('click', () => toggleCharModal(false));

$('btnSaveChar').addEventListener('click', async () => {
  const name = $('newCharName').value.trim();
  if (!name) { toast('Giv figuren et navn først.'); return; }
  const marks = $('newCharMarks').value.split('\n').map(s => s.trim()).filter(Boolean);
  let masterDataUrl = null;
  if ($('newCharFile').files[0]) masterDataUrl = await fileToDataUrl($('newCharFile').files[0]);
  try {
    const res = await api('/api/characters', {
      method: 'POST',
      body: JSON.stringify({
        name,
        description: $('newCharDesc').value.trim(),
        stylePrompt: $('newCharStyle').value.trim(),
        signatureMarks: marks,
        masterDataUrl,
      }),
    });
    state.characters = res.characters;
    toggleCharModal(false);
    $('newCharName').value = '';
    $('newCharDesc').value = '';
    $('newCharMarks').value = '';
    $('newCharFile').value = '';
    await selectCharacter(res.character.id, 'idle');
    toast(`Karakter '${name}' oprettet i biblioteket ✓`);
  } catch (e) {
    toast('Kunne ikke oprette karakter: ' + e.message);
  }
});

$('btnNewAction').addEventListener('click', async () => {
  if (!state.charId) return;
  const name = prompt('Navn på ny handling (fx: Vink, Gå-cyklus, Tal & gestikulér):');
  if (!name || !name.trim()) return;
  try {
    const res = await api(`/api/characters/${state.charId}/actions`, {
      method: 'POST',
      body: JSON.stringify({ name: name.trim() }),
    });
    state.characters = res.characters;
    await selectAction(state.charId, res.action.id, false);
    switchTab('nb3');
    toast(`Handling '${name.trim()}' oprettet!`);
  } catch (e) {
    toast('Kunne ikke oprette handling: ' + e.message);
  }
});

// Global Undo / Redo buttons & Cmd+Z / Ctrl+Z shortcuts (works in Karakter-studie, Scene-studie & Samlet film!)
function dispatchUndo() {
  if (typeof filmState !== 'undefined' && filmState.active) {
    if (typeof window.undoFilm === 'function') window.undoFilm();
  } else if (typeof sceneState !== 'undefined' && sceneState.active) {
    if (typeof window.undoScene === 'function') window.undoScene();
  } else {
    undoChar();
  }
}
function dispatchRedo() {
  if (typeof filmState !== 'undefined' && filmState.active) {
    if (typeof window.redoFilm === 'function') window.redoFilm();
  } else if (typeof sceneState !== 'undefined' && sceneState.active) {
    if (typeof window.redoScene === 'function') window.redoScene();
  } else {
    redoChar();
  }
}

if ($('btnUndo')) $('btnUndo').addEventListener('click', dispatchUndo);
if ($('btnRedo')) $('btnRedo').addEventListener('click', dispatchRedo);

// Keyboard shortcuts
window.addEventListener('keydown', e => {
  const inField = ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName);
  const mod = e.metaKey || e.ctrlKey;
  if (mod && !inField && e.key.toLowerCase() === 'z') {
    e.preventDefault();
    if (e.shiftKey) dispatchRedo();
    else dispatchUndo();
    return;
  }
  if (mod && !inField && e.key.toLowerCase() === 'y') {
    e.preventDefault();
    dispatchRedo();
    return;
  }

  if (typeof sceneState !== 'undefined' && sceneState.active) return;
  if (typeof filmState !== 'undefined' && filmState.active) return;
  if (e.key === 'Escape' && state.pinMode) { setPinMode(false); return; }
  if (inField) return;
  if (e.code === 'Space') { e.preventDefault(); $('btnPlay').click(); }
  else if (e.code === 'ArrowLeft') { e.preventDefault(); $('btnPrev').click(); }
  else if (e.code === 'ArrowRight') { e.preventDefault(); $('btnNext').click(); }
});

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}

function escapeHtml(str) {
  return String(str || '').replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
}

/* === v3/v4: RIFE 2x/4x Control (also wired to Export & Scene), Disney Timing Presets & Safe Scoped Stabilizers === */
function updateRifePillUI() {
  document.querySelectorAll('.rife-opt').forEach(btn => {
    btn.classList.toggle('active', Number(btn.dataset.rife) === state.rifeFactor);
  });
  const badge = $('expRifeBadge');
  if (badge) {
    if (state.rifeFactor > 1 && state.rifeSeq) {
      badge.textContent = `RIFE: ${state.rifeFactor}× aktiv (${state.rifeSeq.totalCount} fr)`;
      badge.className = 'badge badge-ok';
    } else {
      badge.textContent = 'RIFE: Off';
      badge.className = 'badge';
    }
  }
}

async function setRifeFactor(factor, silent = false) {
  const f = Number(factor) || 1;
  if (f <= 1) {
    state.rifeFactor = 1;
    state.rifeSeq = null;
    state.rifePlayIdx = 0;
    if (state.action) state.action.rifeExportFactor = 1;
    updateRifePillUI();
    updateHud();
    if (!silent) {
      scheduleSave();
      toast('RIFE slået fra — viser originale håndtegnede frames');
    }
    return;
  }
  if (!state.charId || !state.actionId) return;
  if (!silent) toast(`Beregner RIFE ${f}× (separat RGB + Alpha-pass)...`);
  try {
    const manifest = await api(`/api/characters/${state.charId}/actions/${state.actionId}/interpolate`, {
      method: 'POST',
      body: JSON.stringify({ factor: f, inkCrispness: 0.35 }),
    });
    // Preload interpolated RIFE PNGs cleanly
    const toLoad = (manifest.frames || []).filter(item => item.isInterpolated && item.rifeFile);
    await Promise.all(toLoad.map(item => new Promise(resolve => {
      const key = `${state.charId}/${state.actionId}/${item.rifeFile}`;
      if (state.rifeImages.has(key)) return resolve();
      const im = new Image();
      im.onload = () => { state.rifeImages.set(key, im); resolve(); };
      im.onerror = () => resolve();
      im.src = `/api/characters/${state.charId}/${state.actionId}/frames_rife/${encodeURIComponent(item.rifeFile)}`;
    })));
    state.rifeFactor = f;
    state.rifeSeq = manifest;
    state.rifePlayIdx = 0;
    if (state.action) state.action.rifeExportFactor = f;
    updateRifePillUI();
    updateHud();
    if (!silent) {
      toast(`RIFE ${f}× klar (${manifest.totalCount} frames · ${manifest.model}${manifest.cacheHit ? ' · cache' : ''})`);
    }
  } catch (e) {
    state.rifeFactor = 1;
    state.rifeSeq = null;
    updateRifePillUI();
    toast(e.message);
  }
}

document.querySelectorAll('.rife-opt').forEach(btn => {
  btn.addEventListener('click', () => setRifeFactor(Number(btn.dataset.rife)));
});

if ($('fSkipInterpCheck')) {
  $('fSkipInterpCheck').addEventListener('change', e => {
    const f = getActiveFrames()[state.frameIdx];
    if (!f) return;
    pushCharUndo();
    f.skipInterpAfter = e.target.checked;
    renderFilmstrip();
    scheduleSave();
  });
}

document.querySelectorAll('.timing-apply-btn').forEach(btn => {
  btn.addEventListener('click', async () => {
    if (!state.charId || !state.actionId) return;
    pushCharUndo();
    try {
      const res = await api(`/api/characters/${state.charId}/actions/${state.actionId}/timing-preset`, {
        method: 'POST',
        body: JSON.stringify({ preset: btn.dataset.tpreset }),
      });
      state.action = res.action;
      state.timingPreset = 'xsheet';
      $('timingPresetSelect').value = 'xsheet';
      renderFilmstrip();
      syncInspectorToFrame();
      updateHud();
      if (state.rifeFactor > 1) setRifeFactor(state.rifeFactor, true);
      toast(`Anvendte timing-kurve: ${btn.textContent} ✓`);
    } catch (e) {
      toast('Timing-fejl: ' + e.message);
    }
  });
});

if ($('btnStabIdle')) {
  $('btnStabIdle').addEventListener('click', async () => {
    if (!state.charId || !state.actionId) return;
    const startIdx = parseInt($('stabStartSel').value || '0', 10);
    const endIdx = parseInt($('stabEndSel').value || '0', 10);
    if (endIdx <= startIdx) { toast('Vælg et interval med mindst 2 frames.'); return; }
    pushCharUndo();
    try {
      const res = await api(`/api/characters/${state.charId}/actions/${state.actionId}/stabilize`, {
        method: 'POST',
        body: JSON.stringify({ mode: 'idle_range', startIdx, endIdx, anchorIdx: startIdx }),
      });
      state.action = res.action;
      state.gaps = res.gaps || state.gaps;
      renderFilmstrip();
      syncInspectorToFrame();
      if (state.rifeFactor > 1) setRifeFactor(state.rifeFactor, true);
      toast(`Stabiliserede ${(res.changes || []).length} idle-frames (hoved/torso-lås) ✓`);
    } catch (e) {
      toast('Stabiliseringsfejl: ' + e.message);
    }
  });
}

if ($('btnStabFoot')) {
  $('btnStabFoot').addEventListener('click', async () => {
    if (!state.charId || !state.actionId) return;
    if (state.frameIdx <= 0) { toast('Vælg frame 2 eller senere for at låse standfod til forrige frame.'); return; }
    pushCharUndo();
    try {
      const res = await api(`/api/characters/${state.charId}/actions/${state.actionId}/stabilize`, {
        method: 'POST',
        body: JSON.stringify({ mode: 'stand_foot', frameIdx: state.frameIdx, refIdx: state.frameIdx - 1 }),
      });
      state.action = res.action;
      state.gaps = res.gaps || state.gaps;
      renderFilmstrip();
      syncInspectorToFrame();
      if (state.rifeFactor > 1) setRifeFactor(state.rifeFactor, true);
      toast(`Låste standfod på frame ${state.frameIdx + 1} (offsetX: ${res.change?.offsetX ?? 0} px) ✓`);
    } catch (e) {
      toast('Fod-lås fejl: ' + e.message);
    }
  });
}

if ($('btnResetAllOffsets')) {
  $('btnResetAllOffsets').addEventListener('click', async () => {
    if (!state.charId || !state.actionId) return;
    pushCharUndo();
    try {
      const res = await api(`/api/characters/${state.charId}/actions/${state.actionId}/stabilize`, {
        method: 'POST',
        body: JSON.stringify({ mode: 'reset_offsets', scope: 'all' }),
      });
      state.action = res.action;
      state.gaps = res.gaps || state.gaps;
      renderFilmstrip();
      syncInspectorToFrame();
      if (state.rifeFactor > 1) setRifeFactor(state.rifeFactor, true);
      toast('Alle X/Y-offsets nulstillet ✓');
    } catch (e) {
      toast('Nulstillingsfejl: ' + e.message);
    }
  });
}

init();


// ---- Opdatering via GitHub Releases ----
async function checkForUpdate() {
  try {
    const u = await api('/api/update/check');
    const b = $('btnUpdate');
    if (!u.available) return;
    b.textContent = '⬆ Opdatér til ' + u.latest;
    b.title = (u.notes || 'Ny version klar').slice(0, 400);
    b.classList.remove('hidden');
    b.onclick = async () => {
      if (!confirm('Opdatér CelStudio til ' + u.latest + '?\n\n' + (u.notes || '') + '\n\nDine tegninger, scener og film bevares.')) return;
      b.disabled = true; b.textContent = 'Henter…';
      try {
        await api('/api/update/apply', { method: 'POST', body: JSON.stringify({}) });
        b.textContent = 'Genstarter…';
        const t0 = Date.now();
        const poll = setInterval(async () => {
          try { await fetch('/api/system'); if (Date.now() - t0 > 2000) { clearInterval(poll); location.reload(); } } catch (e) {}
        }, 800);
      } catch (e) { toast('Opdatering fejlede: ' + e.message); b.disabled = false; b.textContent = '⬆ Opdatér'; }
    };
  } catch (e) { /* offline: ignorér */ }
}
setTimeout(checkForUpdate, 2500);
