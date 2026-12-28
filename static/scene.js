/* CelStudio v5 — Multi-Aspect Multiplane Scene Compositor (9:16 Reels, Bubbles, Visibility, RIFE, Parenting & Undo) */

window.CEL_ASPECT_PRESETS = {
  '16:9': { width: 1280, height: 720, label: '16:9 Widescreen' },
  '9:16': { width: 1080, height: 1920, label: '9:16 Reels' },
  '4:5': { width: 1080, height: 1350, label: '4:5 Feed' },
  '1:1': { width: 1080, height: 1080, label: '1:1 Kvadrat' },
};

window.detectAspectKey = function detectAspectKey(w, h) {
  const r = (Number(w) || 1280) / Math.max(1, Number(h) || 720);
  if (r < 0.7) return '9:16';
  if (r < 0.9) return '4:5';
  if (r < 1.15) return '1:1';
  return '16:9';
};

window.applyFrameAspect = function applyFrameAspect(frameEl, canvasEl, w, h) {
  const W = Number(w) || 1280;
  const H = Number(h) || 720;
  if (canvasEl && (canvasEl.width !== W || canvasEl.height !== H)) {
    canvasEl.width = W;
    canvasEl.height = H;
  }
  if (frameEl) {
    frameEl.style.aspectRatio = `${W} / ${H}`;
    frameEl.classList.toggle('portrait', H >= W);
  }
};

window.convertWebmBlobToMp4 = async function convertWebmBlobToMp4(webmBlob, filename, extraQuery = '') {
  const url = `/api/convert-mp4?name=${encodeURIComponent(filename)}${extraQuery ? '&' + extraQuery : ''}`;
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'video/webm' },
    body: webmBlob,
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try { const d = await res.json(); msg = d.error || msg; } catch (_) {}
    throw new Error(msg);
  }
  const mp4Blob = await res.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(mp4Blob);
  a.download = filename.endsWith('.mp4') ? filename : filename + '.mp4';
  a.click();
};

const sceneState = {
  active: false,
  scenes: [],
  sceneId: null,
  scene: null,
  selectedLayerId: null,
  playing: true,
  tMs: 0,
  lastTs: 0,
  saveTimer: null,
  pinMode: false,
  pendingPin: null,
  selectedCommentId: null,
  opts: {
    camera: true,
    path: true,
    pins: true,
    safe: false,
    safeZones: false,
    easterEggs: true,
    smartPreview: true,
    gpuPreview: true,
    subtitles: true,
  },
  projectFilter: '',
  projectsSummary: null,
  smartFrame: null,
  smartTimer: null,
  focalMode: false,
  // Caches (shared with film.js!)
  assetImgs: new Map(), // sceneId/file -> Image
  actionData: new Map(), // charId/actionId -> playback JSON (RIFE-aware)
  actionImgs: new Map(), // url -> Image
  // Dragging directly on stage
  dragging: false,
  dragMoved: false,
  dragStartClient: null,
  dragStartPos: null,
  // v4/v5: Scene Undo / Redo history (35 steps)
  undoStack: [],
  redoStack: [],
  lastUndoKey: null,
  lastUndoTs: 0,
};

const sCanvas = $('sceneCanvas');
const sCtx = sCanvas.getContext('2d');

function captureSceneSnapshot() {
  if (!sceneState.scene) return null;
  return JSON.stringify({
    name: sceneState.scene.name,
    width: sceneState.scene.width,
    height: sceneState.scene.height,
    aspect: sceneState.scene.aspect,
    durationMs: sceneState.scene.durationMs,
    styleMode: sceneState.scene.styleMode,
    fx: sceneState.scene.fx,
    camera: sceneState.scene.camera,
    layers: sceneState.scene.layers,
    comments: sceneState.scene.comments,
    selectedLayerId: sceneState.selectedLayerId,
  });
}

function pushSceneUndo(coalesceKey = null) {
  const snap = captureSceneSnapshot();
  if (!snap) return;
  const now = Date.now();
  if (coalesceKey && sceneState.lastUndoKey === coalesceKey && (now - sceneState.lastUndoTs) < 550 && sceneState.undoStack.length > 0) {
    sceneState.lastUndoTs = now;
    return;
  }
  sceneState.lastUndoKey = coalesceKey;
  sceneState.lastUndoTs = now;
  sceneState.undoStack.push(snap);
  if (sceneState.undoStack.length > 35) sceneState.undoStack.shift();
  sceneState.redoStack.length = 0;
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
}

async function restoreSceneSnapshot(snapStr) {
  const snap = JSON.parse(snapStr);
  sceneState.scene.name = snap.name;
  sceneState.scene.width = snap.width || 1280;
  sceneState.scene.height = snap.height || 720;
  sceneState.scene.aspect = snap.aspect || window.detectAspectKey(sceneState.scene.width, sceneState.scene.height);
  sceneState.scene.durationMs = snap.durationMs;
  sceneState.scene.styleMode = snap.styleMode;
  sceneState.scene.fx = snap.fx;
  sceneState.scene.camera = snap.camera;
  sceneState.scene.layers = snap.layers;
  sceneState.scene.comments = snap.comments;
  sceneState.selectedLayerId = snap.selectedLayerId || (snap.layers[0]?.id || null);
  $('actionNameInput').value = sceneState.scene.name || '';
  $('sDurInput').value = ((sceneState.scene.durationMs || 7000) / 1000).toFixed(1);
  $('sScrubSlider').max = sceneState.scene.durationMs || 7000;
  if ($('sFormatSelect')) $('sFormatSelect').value = sceneState.scene.aspect;
  if ($('sStyleMode')) $('sStyleMode').value = sceneState.scene.styleMode || (sceneState.scene.aspect === '9:16' ? 'spiderverse' : 'classic');
  if ($('sBassPulse')) {
    const bp = Number(sceneState.scene.fx?.bassPulse || 0);
    $('sBassPulse').value = bp;
    if ($('sBassPulseVal')) $('sBassPulseVal').textContent = `${Math.round(bp * 100)}%`;
  }
  if ($('sSpeedLines')) {
    const sl = Number(sceneState.scene.fx?.speedLines || 0);
    $('sSpeedLines').value = sl;
    if ($('sSpeedLinesVal')) $('sSpeedLinesVal').textContent = `${Math.round(sl * 100)}%`;
  }
  window.applyFrameAspect($('sceneCanvasFrame'), sCanvas, sceneState.scene.width, sceneState.scene.height);
  await window.preloadSceneResources(sceneState.scene);
  renderLayerStack();
  renderMultiTrack();
  syncLayerInspector();
  syncCameraInspector();
  renderSceneComments();
  renderScenePins();
  updateSceneHud();
  scheduleSceneSave();
}

window.undoScene = function undoScene() {
  if (!sceneState.undoStack.length || !sceneState.scene) return;
  const cur = captureSceneSnapshot();
  if (cur) sceneState.redoStack.push(cur);
  const prev = sceneState.undoStack.pop();
  sceneState.lastUndoKey = null;
  restoreSceneSnapshot(prev);
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
  toast('Scene fortrudt (Cmd+Z)');
};

window.redoScene = function redoScene() {
  if (!sceneState.redoStack.length || !sceneState.scene) return;
  const cur = captureSceneSnapshot();
  if (cur) sceneState.undoStack.push(cur);
  const next = sceneState.redoStack.pop();
  sceneState.lastUndoKey = null;
  restoreSceneSnapshot(next);
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
  toast('Scene gendannet (Cmd+Shift+Z)');
};

/* === Global 3-Way Mode Switching (Karakter-studie <-> Scene-studie <-> Samlet film) === */
window.switchAppMode = async function switchAppMode(mode) {
  const isChar = mode === 'character';
  const isScene = mode === 'scene';
  const isFilm = mode === 'film';
  sceneState.active = isScene;
  if (typeof filmState !== 'undefined') filmState.active = isFilm;

  $('charView').classList.toggle('view-hidden', !isChar);
  $('sceneView').classList.toggle('view-hidden', !isScene);
  if ($('filmView')) $('filmView').classList.toggle('view-hidden', !isFilm);

  $('modeCharBtn').classList.toggle('active', isChar);
  $('modeSceneBtn').classList.toggle('active', isScene);
  if ($('modeFilmBtn')) $('modeFilmBtn').classList.toggle('active', isFilm);

  if (!isChar) {
    state.playing = false;
    $('btnPlay').textContent = 'Afspil';
    setPinMode(false);
  }
  if (!isScene) {
    sceneState.playing = false;
    $('sBtnPlay').textContent = 'Afspil';
    setScenePinMode(false);
  }
  if (!isFilm && typeof window.pauseFilmPlayback === 'function') {
    window.pauseFilmPlayback();
  }

  if (isScene) {
    sceneState.actionData.clear();
    if (!sceneState.scene) {
      await initSceneStudio();
    } else {
      $('actionNameInput').value = sceneState.scene.name || '';
      populateAddCharSelect();
      await window.preloadSceneResources(sceneState.scene);
    }
  } else if (isFilm) {
    if (typeof window.initOrRefreshFilmStudio === 'function') {
      await window.initOrRefreshFilmStudio();
    }
  } else {
    if (state.action) $('actionNameInput').value = state.action.name || '';
  }
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
};

$('modeCharBtn').addEventListener('click', () => window.switchAppMode('character'));
$('modeSceneBtn').addEventListener('click', () => window.switchAppMode('scene'));
if ($('modeFilmBtn')) $('modeFilmBtn').addEventListener('click', () => window.switchAppMode('film'));

// Share topbar controls smoothly when in Scene mode
$('actionNameInput').addEventListener('input', e => {
  if (sceneState.active && sceneState.scene) {
    pushSceneUndo('scene_name');
    sceneState.scene.name = e.target.value;
    scheduleSceneSave();
  }
});

$('btnPinMode').addEventListener('click', () => {
  if (sceneState.active) {
    setPinMode(false);
    setScenePinMode(!sceneState.pinMode);
  } else if (typeof filmState !== 'undefined' && filmState.active) {
    setPinMode(false);
    toast('Kommentar-nåle bruges i Karakter-studiet eller Scene-studiet.');
  }
});

$('btnQuickExport').addEventListener('click', () => {
  if (sceneState.active) switchSceneTab('sexport');
  else if (typeof filmState !== 'undefined' && filmState.active) {
    $('fExpMp4')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
});

/* === Scene Data & Caching === */
async function loadProjectsSummary() {
  try {
    const sum = await api('/api/projects/summary');
    sceneState.projectsSummary = sum;
    const sel = $('sceneProjectFilter');
    if (!sel) return;
    const prev = sel.value || sceneState.projectFilter || '';
    sel.innerHTML = '<option value="">All Projects</option>';
    (sum.projects || []).forEach(p => {
      const fb = p.openFeedbackCount ? ` · ${p.openFeedbackCount}✎` : '';
      sel.add(new Option(`${p.title} (${p.sceneCount}${fb})`, p.id));
    });
    if ((sum.unassignedSceneIds || []).length > 0) {
      sel.add(new Option(`Other Scenes (${sum.unassignedSceneIds.length})`, '__unassigned__'));
    }
    sel.value = prev;
    sceneState.projectFilter = sel.value || '';
  } catch (_) {}
}

async function loadV9HwCapabilities() {
  const badge = $('v9HwBadge');
  if (!badge) return;
  try {
    const sys = await api('/api/system');
    const parts = [];
    if (sys.metalGpu?.metal) parts.push(`⚡ ${sys.metalGpu.device || 'Metal'}`);
    if (sys.coremlDepth?.model) parts.push('Depth V2');
    if (sys.whisper?.cli && sys.whisper?.model) parts.push('Whisper');
    badge.textContent = parts.length ? parts.join(' · ') : `v${sys.version || '9.0'} CPU`;
  } catch (_) {
    badge.textContent = 'v9.0 Local';
  }
}

async function initSceneStudio() {
  try {
    const [res] = await Promise.all([api('/api/scenes'), loadProjectsSummary(), loadV9HwCapabilities()]);
    sceneState.scenes = res.scenes || [];
    populateAddCharSelect();
    renderSceneList();
    if (sceneState.scenes.length > 0) {
      await selectScene(sceneState.scenes[0].id);
    }
  } catch (e) {
    toast('Scene-indlæsning fejlede: ' + e.message);
  }
}

function populateAddCharSelect() {
  const sel = $('addCharLayerSel');
  sel.innerHTML = '';
  (state.characters || []).forEach(c => sel.add(new Option(c.name, c.id)));
}

function scheduleSceneSave() {
  if (!sceneState.sceneId || !sceneState.scene) return;
  if (sceneState.scene.locked) {
    toast('Scene is locked. Unlock before saving changes.');
    return;
  }
  setSaveStatus('saving');
  clearTimeout(sceneState.saveTimer);
  sceneState.saveTimer = setTimeout(async () => {
    try {
      const payload = {
        name: sceneState.scene.name,
        width: sceneState.scene.width || 1280,
        height: sceneState.scene.height || 720,
        aspect: sceneState.scene.aspect || window.detectAspectKey(sceneState.scene.width, sceneState.scene.height),
        durationMs: sceneState.scene.durationMs,
        fps: sceneState.scene.fps,
        styleMode: sceneState.scene.styleMode,
        fx: sceneState.scene.fx,
        activeTake: sceneState.scene.activeTake,
        takes: sceneState.scene.takes,
        camera: sceneState.scene.camera,
        layers: sceneState.scene.layers,
        comments: sceneState.scene.comments,
      };
      if (typeof sceneState.scene.revision === 'number') {
        payload.baseRevision = sceneState.scene.revision;
      }
      const res = await api(`/api/scenes/${sceneState.sceneId}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      if (res?.scene && typeof res.scene.revision === 'number') {
        sceneState.scene.revision = res.scene.revision;
        sceneState.lastSavedRevision = res.scene.revision;
      }
      setSaveStatus('saved');
      const r = await api('/api/scenes');
      sceneState.scenes = r.scenes || [];
      renderSceneList();
    } catch (e) {
      if (String(e.message || '').includes('revision conflict')) {
        toast('Scene ændret eksternt (konflikt) — genindlæs for at hente nyeste version.');
      } else {
        toast('Could not save scene: ' + e.message);
      }
    } finally {
      sceneState.saveTimer = null;
    }
  }, 350);
}

window.resolveSceneTake = function resolveSceneTake(sc) {
  if (!sc || !sc.takes) return sc;
  const key = sc.activeTake || 'A';
  const tk = sc.takes[key];
  if (!tk) return sc;
  return { ...sc, ...tk };
};

window.preloadSceneResources = async function preloadSceneResources(scene) {
  const eff = window.resolveSceneTake(scene);
  if (!eff) return;
  const jobs = [];
  for (const layer of eff.layers || []) {
    if ((layer.type === 'image' || layer.type === 'video') && layer.file) {
      const key = `${eff.id}/${layer.file}`;
      if (!sceneState.assetImgs.has(key)) {
        const srcUrl = layer.file.startsWith('library/')
          ? `/api/${layer.file}`
          : `/api/scenes/${eff.id}/assets/${encodeURIComponent(layer.file)}`;
        if (layer.type === 'video') {
          const vid = document.createElement('video');
          vid.muted = true;
          vid.playsInline = true;
          vid.preload = 'metadata';
          vid.src = srcUrl;
          sceneState.assetImgs.set(key, vid);
        } else {
          jobs.push(new Promise(resolve => {
            const im = new Image();
            im.onload = () => { sceneState.assetImgs.set(key, im); resolve(); };
            im.onerror = () => resolve();
            im.src = srcUrl;
          }));
        }
      }
    } else if (layer.type === 'character' && layer.charId) {
      for (const clip of layer.actionClips || []) {
        const akey = `${layer.charId}/${clip.actionId}`;
        if (!sceneState.actionData.has(akey)) {
          jobs.push((async () => {
            try {
              const adata = await api(`/api/characters/${layer.charId}/actions/${clip.actionId}/playback`);
              sceneState.actionData.set(akey, adata);
              await Promise.all((adata.frames || []).map(f => new Promise(res => {
                const url = f.url || `/api/characters/${layer.charId}/actions/${clip.actionId}/frames/${encodeURIComponent(f.file)}`;
                if (sceneState.actionImgs.has(url)) return res();
                const im = new Image();
                im.onload = () => { sceneState.actionImgs.set(url, im); res(); };
                im.onerror = () => res();
                im.src = url;
              })));
            } catch (_) {}
          })());
        }
      }
    }
  }
  await Promise.all(jobs);
};

async function selectScene(sceneId) {
  sceneState.sceneId = sceneId;
  const sc = await api(`/api/scenes/${sceneId}`);
  sc.width = Number(sc.width || 1280);
  sc.height = Number(sc.height || 720);
  sc.aspect = sc.aspect || window.detectAspectKey(sc.width, sc.height);
  sceneState.scene = sc;
  sceneState.tMs = 0;
  sceneState.playing = true;
  sceneState.undoStack = [];
  sceneState.redoStack = [];
  sceneState.lastUndoKey = null;
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();

  window.applyFrameAspect($('sceneCanvasFrame'), sCanvas, sc.width, sc.height);
  if ($('sFormatSelect')) $('sFormatSelect').value = sc.aspect;
  if ($('sBtnLock')) {
    $('sBtnLock').textContent = sc.locked ? '🔒 Locked' : '🔓 Unlocked';
    $('sBtnLock').classList.toggle('btn-locked', !!sc.locked);
  }
  if ($('sTakeSel')) {
    const sel = $('sTakeSel');
    const keys = Object.keys(sc.takes || {});
    sel.innerHTML = (keys.length ? keys : ['A', 'B']).map(k => `<option value="${escapeHtml(k)}">${escapeHtml(k)}</option>`).join('');
    sel.value = sc.activeTake || 'A';
  }
  if ($('sStyleMode')) $('sStyleMode').value = sc.styleMode || (sc.aspect === '9:16' ? 'spiderverse' : 'classic');
  if ($('sBassPulse')) {
    const bp = Number(sc.fx?.bassPulse || 0);
    $('sBassPulse').value = bp;
    if ($('sBassPulseVal')) $('sBassPulseVal').textContent = `${Math.round(bp * 100)}%`;
  }
  if ($('sSpeedLines')) {
    const sl = Number(sc.fx?.speedLines || 0);
    $('sSpeedLines').value = sl;
    if ($('sSpeedLinesVal')) $('sSpeedLinesVal').textContent = `${Math.round(sl * 100)}%`;
  }
  if ($('sFxHandheld')) $('sFxHandheld').checked = !!(sc.fx?.handheld && sc.fx.handheld.enabled !== false);
  if ($('sFxDof')) $('sFxDof').checked = !!(sc.fx?.dof && sc.fx.dof.enabled !== false);
  if ($('sFxLiveMatch')) $('sFxLiveMatch').checked = !!(sc.fx?.liveActionMatch && sc.fx.liveActionMatch.enabled !== false);
  if ($('sFxPaperTex')) $('sFxPaperTex').checked = !!sc.fx?.paperTexture;
  if ($('sFxAmbient')) $('sFxAmbient').value = sc.fx?.ambient?.preset || '';
  if ($('sFxGrade')) $('sFxGrade').value = sc.fx?.filmGrade?.preset || '';

  $('sBtnPlay').textContent = 'Pause';
  $('actionNameInput').value = sc.name || sceneId;
  $('sDurInput').value = ((sc.durationMs || 7000) / 1000).toFixed(1);
  $('sScrubSlider').max = sc.durationMs || 7000;
  $('sScrubSlider').value = 0;

  const charLayer = (sc.layers || []).find(l => l.type === 'character');
  sceneState.selectedLayerId = charLayer ? charLayer.id : (sc.layers[0]?.id || null);

  await window.preloadSceneResources(sc);
  renderSceneList();
  renderLayerStack();
  renderMultiTrack();
  syncLayerInspector();
  syncCameraInspector();
  renderSceneComments();
  renderScenePins();
  updateSceneHud();
}

window.openSceneInEditor = async function openSceneInEditor(sceneId) {
  await window.switchAppMode('scene');
  await selectScene(sceneId);
};

function getSelectedLayer() {
  if (!sceneState.scene) return null;
  return (sceneState.scene.layers || []).find(l => l.id === sceneState.selectedLayerId) || null;
}

/* === Math: v8 Easing Curves, Keyframe Evaluation & Curved Arcs === */
function applyEase(t, kind) {
  t = Math.max(0, Math.min(1, Number(t) || 0));
  if (!kind || kind === 'linear') return t;
  if (kind === 'easeIn') return t * t;
  if (kind === 'easeOut') return 1 - (1 - t) * (1 - t);
  if (kind === 'easeInOut') return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
  if (kind === 'backOut' || kind === 'overshoot') {
    const c1 = 1.70158, c3 = c1 + 1;
    return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
  }
  if (kind === 'backIn') {
    const c1 = 1.70158, c3 = c1 + 1;
    return c3 * t * t * t - c1 * t * t;
  }
  if (kind === 'backInOut') {
    const c1 = 1.70158, c2 = c1 * 1.525;
    return t < 0.5
      ? (Math.pow(2 * t, 2) * ((c2 + 1) * 2 * t - c2)) / 2
      : (Math.pow(2 * t - 2, 2) * ((c2 + 1) * (t * 2 - 2) + c2) + 2) / 2;
  }
  if (kind === 'elasticOut') {
    if (t === 0 || t === 1) return t;
    return Math.pow(2, -10 * t) * Math.sin((t * 10 - 0.75) * ((2 * Math.PI) / 3)) + 1;
  }
  if (kind === 'bounceOut') {
    const n1 = 7.5625, d1 = 2.75;
    if (t < 1 / d1) return n1 * t * t;
    if (t < 2 / d1) { const u = t - 1.5 / d1; return n1 * u * u + 0.75; }
    if (t < 2.5 / d1) { const u = t - 2.25 / d1; return n1 * u * u + 0.9375; }
    const u = t - 2.625 / d1; return n1 * u * u + 0.984375;
  }
  const m = String(kind).match(/cubic-bezier\(\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*\)/);
  if (m) {
    const x1 = parseFloat(m[1]), y1 = parseFloat(m[2]), x2 = parseFloat(m[3]), y2 = parseFloat(m[4]);
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    let s = t;
    for (let i = 0; i < 6; i++) {
      const xs = ((ax * s + bx) * s + cx) * s - t;
      const dx = (3 * ax * s + 2 * bx) * s + cx;
      if (Math.abs(xs) < 1e-4 || Math.abs(dx) < 1e-5) break;
      s = Math.max(0, Math.min(1, s - xs / dx));
    }
    return ((ay * s + by) * s + cy) * s;
  }
  return t;
}

function evalKeyframes(kfs, tMs, defaults) {
  if (!kfs || !kfs.length) return { ...defaults };
  const sorted = [...kfs].sort((a, b) => a.t - b.t);
  if (tMs <= sorted[0].t) return { ...defaults, ...sorted[0] };
  if (tMs >= sorted[sorted.length - 1].t) return { ...defaults, ...sorted[sorted.length - 1] };
  for (let i = 0; i < sorted.length - 1; i++) {
    const a = sorted[i], b = sorted[i + 1];
    if (tMs >= a.t && tMs <= b.t) {
      const raw = (tMs - a.t) / Math.max(1, b.t - a.t);
      const u = applyEase(raw, b.ease || a.ease || 'easeInOut');
      const out = { ...defaults, ease: b.ease || 'easeInOut', arc: b.arc || 0, arcX: b.arcX || 0 };
      ['x', 'y', 'scale', 'scaleX', 'scaleY', 'rot', 'zoom', 'opacity'].forEach(k => {
        if (a[k] !== undefined || b[k] !== undefined) {
          const defVal = (k.includes('scale') || k === 'zoom' || k === 'opacity') ? 1 : 0;
          const va = a[k] ?? defaults[k] ?? defVal;
          const vb = b[k] ?? defaults[k] ?? defVal;
          out[k] = va + (vb - va) * u;
        }
      });
      const arc = Number(b.arc || 0);
      if (arc) out.y = (out.y ?? defaults.y ?? 0) + 4 * raw * (1 - raw) * arc;
      const arcX = Number(b.arcX || 0);
      if (arcX) out.x = (out.x ?? defaults.x ?? 0) + 4 * raw * (1 - raw) * arcX;
      return out;
    }
  }
  return { ...defaults };
}

function upsertKeyframe(kfs, tMs, patch, defaults) {
  const snap = 90;
  let kf = kfs.find(k => Math.abs(k.t - tMs) <= snap);
  if (!kf) {
    const cur = evalKeyframes(kfs, tMs, defaults);
    kf = { ...cur, t: Math.round(tMs) };
    kfs.push(kf);
    kfs.sort((a, b) => a.t - b.t);
  }
  Object.assign(kf, patch);
  return kf;
}

function pickActionFrame(adata, localMs, speed, loop, phaseOffsetMs = 0) {
  const frames = (adata.frames || []).filter(f => f.enabled !== false);
  if (!frames.length) return null;
  const total = frames.reduce((s, f) => s + (Number(f.durationMs) || 100), 0);
  let ms = Math.max(0, (localMs + Number(phaseOffsetMs || 0)) * (Number(speed) || 1));
  if (loop && total > 0) ms = ms % total;
  else ms = Math.min(ms, Math.max(0, total - 1));
  let acc = 0;
  for (const f of frames) {
    acc += Number(f.durationMs) || 100;
    if (ms < acc) return f;
  }
  return frames[frames.length - 1];
}

function evalLayerBase(layer, tMs, sc = sceneState.scene) {
  const W = sc?.width || 1280;
  const H = sc?.height || 720;
  const tr = evalKeyframes(layer.keyframes, tMs, { x: W / 2, y: H / 2, scale: 1, rot: 0 });
  let by = 0, brot = 0;
  if (layer.bob && Number(layer.bob.amp) > 0) {
    const phOff = Number(layer.loopPhaseOffset || 0) / 1000;
    const ph = ((tMs / 1000) + phOff) * (Number(layer.bob.freq) || 1.6);
    by = Math.sin(ph) * Number(layer.bob.amp);
    brot = Math.cos(ph * 0.82) * (Number(layer.bob.rotAmp) || Number(layer.bob.amp) * 0.22);
  }
  return { x: tr.x, y: tr.y + by, scale: tr.scale, rot: (tr.rot || 0) + brot };
}

function evalLayerWorld(layer, tMs, sc = sceneState.scene, depth = 0) {
  const own = evalLayerBase(layer, tMs, sc);
  const par = layer.parent;
  if (!par || !par.layerId || depth > 4 || tMs < (Number(par.startMs) || 0)) return own;
  const pLayer = (sc?.layers || []).find(l => l.id === par.layerId);
  if (!pLayer || pLayer.id === layer.id) return own;
  const t0 = Number(par.startMs) || 0;
  const p0 = evalLayerWorld(pLayer, t0, sc, depth + 1);
  const pt = evalLayerWorld(pLayer, tMs, sc, depth + 1);
  const dScale = pt.scale / Math.max(0.01, p0.scale);
  const dRotDeg = pt.rot - p0.rot;
  const dRot = dRotDeg * Math.PI / 180;
  const rx = (own.x - p0.x) * dScale;
  const ry = (own.y - p0.y) * dScale;
  const cosR = Math.cos(dRot), sinR = Math.sin(dRot);
  return {
    x: pt.x + (rx * cosR - ry * sinR),
    y: pt.y + (rx * sinR + ry * cosR),
    scale: own.scale * dScale,
    rot: own.rot + dRotDeg,
  };
}

/* === v5: Hand-Drawn Comic Speech Bubble / Thought / Shout / Magazine Banner === */
window.drawBubbleLayer = function drawBubbleLayer(c, layer, tMs) {
  const text = String(layer.text || 'Hey!');
  const style = layer.bubbleStyle || 'speech';
  const fontSize = Number(layer.fontSize || (style === 'comicSfx' ? 58 : 34));
  const maxW = Number(layer.maxWidth || (style === 'comicSfx' ? 720 : 480));
  const padX = Math.round(fontSize * 0.85);
  const padY = Math.round(fontSize * 0.6);
  const bg = layer.bgColor || (style === 'shout' || style === 'comicSfx' ? '#FFD84D' : style === 'banner' ? '#D71920' : style === 'badge' ? '#141418' : '#FFF6E5');
  const fg = layer.textColor || (style === 'banner' ? '#FFFFFF' : style === 'badge' ? '#FFD84D' : '#141418');
  const stroke = layer.strokeColor || '#141418';

  let sX = 1, sY = 1;
  if (layer.popAnim !== false && style !== 'badge') {
    const inT = Number(layer.inMs || 0);
    const dtIn = tMs - inT;
    if (dtIn >= 0 && dtIn < 240) {
      const u = dtIn / 240;
      const over = u < 0.65 ? (u / 0.65) * 1.14 : 1.14 - ((u - 0.65) / 0.35) * 0.14;
      sX = over;
      sY = over * (u < 0.65 ? 0.94 : 1.0);
    }
    if (layer.outMs != null) {
      const dtOut = Number(layer.outMs) - tMs;
      if (dtOut >= 0 && dtOut < 140) {
        const u = Math.max(0.01, dtOut / 140);
        sX *= u;
        sY *= u;
      }
    }
  }

  c.save();
  c.scale(Math.max(0.01, sX), Math.max(0.01, sY));
  c.textAlign = 'center';
  c.textBaseline = 'middle';

  if (style === 'comicSfx') {
    const rotDeg = Number(layer.sfxTilt ?? -7);
    c.rotate((rotDeg * Math.PI) / 180);
    c.font = `900 ${fontSize}px Impact, "Arial Black", sans-serif`;
    const lines = text.toUpperCase().split('\n');
    const lh = fontSize * 1.06;
    const startY = -((lines.length - 1) * lh) / 2;
    lines.forEach((ln, i) => {
      const yy = startY + i * lh;
      c.fillStyle = stroke;
      c.fillText(ln, 7, yy + 7);
      c.fillStyle = layer.accentColor || '#FF4D5A';
      c.fillText(ln, -4, yy - 3);
      c.lineWidth = 8;
      c.strokeStyle = stroke;
      c.lineJoin = 'round';
      c.strokeText(ln, 0, yy);
      c.fillStyle = bg;
      c.fillText(ln, 0, yy);
    });
    c.restore();
    return;
  }

  if (style === 'badge') {
    c.font = `700 ${fontSize}px "SF Mono", Menlo, monospace`;
    const tw = c.measureText(text).width;
    const bw = tw + 28, bh = fontSize + 16;
    c.fillStyle = bg;
    c.strokeStyle = '#FFF6E5';
    c.lineWidth = 2;
    c.beginPath();
    c.roundRect(-bw / 2, -bh / 2, bw, bh, 6);
    c.fill();
    c.stroke();
    c.fillStyle = fg;
    c.fillText(text, 0, 0);
    c.restore();
    return;
  }

  if (style === 'comicTitle') {
    const titleTxt = text.toUpperCase();
    const eyebrow = String(layer.eyebrow || '').trim().toUpperCase();
    const tSize = Number(layer.fontSize || 38);
    const eSize = Math.max(14, Math.round(tSize * 0.44));
    c.font = `900 ${tSize}px Impact, "Arial Black", sans-serif`;
    const tw = c.measureText(titleTxt).width;
    c.font = `700 ${eSize}px "SF Mono", Menlo, monospace`;
    const ew = eyebrow ? c.measureText(eyebrow).width : 0;
    const bw = Math.min(Number(layer.maxWidth || 860), Math.max(tw, ew) + 64);
    const eh = eyebrow ? (eSize + 10) : 0;
    const bh = Math.round(tSize * 1.45 + eh + 24);
    const skew = 16;
    c.rotate((Number(layer.titleTilt ?? -2.5) * Math.PI) / 180);
    const drawSlab = (ox, oy, fill, strk, lw) => {
      c.beginPath();
      c.moveTo(-bw / 2 + skew + ox, -bh / 2 + oy);
      c.lineTo(bw / 2 + skew + ox, -bh / 2 + oy);
      c.lineTo(bw / 2 - skew + ox, bh / 2 + oy);
      c.lineTo(-bw / 2 - skew + ox, bh / 2 + oy);
      c.closePath();
      if (fill) { c.fillStyle = fill; c.fill(); }
      if (strk) { c.strokeStyle = strk; c.lineWidth = lw; c.stroke(); }
    };
    drawSlab(8, 8, layer.accentColor2 || '#FF4D5A', null, 0);
    drawSlab(0, 0, '#141418', layer.accentColor || '#FFD84D', 5);
    c.beginPath();
    c.moveTo(-bw / 2 + skew, -bh / 2);
    c.lineTo(-bw / 2 + skew + 18, -bh / 2);
    c.lineTo(-bw / 2 - skew + 18, bh / 2);
    c.lineTo(-bw / 2 - skew, bh / 2);
    c.closePath();
    c.fillStyle = layer.accentColor || '#FFD84D';
    c.fill();
    if (eyebrow) {
      c.font = `700 ${eSize}px "SF Mono", Menlo, monospace`;
      c.fillStyle = '#38D9F5';
      c.fillText(eyebrow, 8, -tSize * 0.45);
      c.font = `900 ${tSize}px Impact, "Arial Black", sans-serif`;
      c.fillStyle = '#FFFFFF';
      c.fillText(titleTxt, 6, eh * 0.45);
    } else {
      c.font = `900 ${tSize}px Impact, "Arial Black", sans-serif`;
      c.fillStyle = '#FFFFFF';
      c.fillText(titleTxt, 6, 0);
    }
    c.restore();
    return;
  }

  c.font = (style === 'banner' ? '900 ' : style === 'factBox' ? '800 ' : '700 ') + fontSize + 'px ' + (
    style === 'banner'
      ? 'Georgia, "Times New Roman", serif'
      : style === 'factBox'
        ? '"Arial Black", Arial, sans-serif'
        : '"Chalkboard SE", "Comic Sans MS", "Marker Felt", sans-serif'
  );

  const paras = text.replace(/\r/g, '').split('\n');
  const lines = [];
  for (const para of paras) {
    let cur = '';
    for (const w of para.split(' ')) {
      const test = cur ? cur + ' ' + w : w;
      if (c.measureText(test).width > maxW - padX * 2 && cur) { lines.push(cur); cur = w; }
      else cur = test;
    }
    lines.push(cur);
  }
  const lh = fontSize * 1.24;
  const maxLineW = Math.max(...lines.map(l => c.measureText(l).width), 40);
  const bw = Math.min(maxW, Math.max(120, maxLineW + padX * 2));
  const bh = Math.max(fontSize * 1.9, lines.length * lh + padY * 2);
  const rx = -bw / 2, ry = -bh / 2;
  const r = style === 'banner' || style === 'factBox' ? 4 : Math.min(28, bh * 0.42);

  c.fillStyle = stroke;
  c.strokeStyle = stroke;
  c.lineWidth = 4.5;
  c.lineJoin = 'round';

  if (style === 'shout') {
    const spikes = 16;
    const drawBurst = (ox, oy) => {
      c.beginPath();
      for (let i = 0; i < spikes * 2; i++) {
        const ang = (i / (spikes * 2)) * Math.PI * 2;
        const mult = i % 2 === 0 ? 1.18 : 0.90;
        const px = ox + Math.cos(ang) * (bw * 0.56) * mult;
        const py = oy + Math.sin(ang) * (bh * 0.62) * mult;
        if (i === 0) c.moveTo(px, py); else c.lineTo(px, py);
      }
      c.closePath();
    };
    drawBurst(6, 6); c.fill();
    c.fillStyle = bg;
    drawBurst(0, 0); c.fill(); c.stroke();
  } else if (style === 'thought') {
    c.beginPath(); c.roundRect(rx + 6, ry + 6, bw, bh, Math.min(44, bh * 0.48)); c.fill();
    c.fillStyle = bg;
    c.beginPath(); c.roundRect(rx, ry, bw, bh, Math.min(44, bh * 0.48)); c.fill(); c.stroke();
    const td = layer.tailDir || 'bl';
    if (td !== 'none') {
      const sx = td.includes('r') ? 1 : -1, sy = td.includes('t') ? -1 : 1;
      [[sx * bw * 0.24, sy * (bh * 0.5 + 14), 11], [sx * bw * 0.34, sy * (bh * 0.5 + 32), 6.5]].forEach(([cx, cy, cr]) => {
        c.beginPath(); c.arc(cx, cy, cr, 0, Math.PI * 2); c.fill(); c.stroke();
      });
    }
  } else {
    c.beginPath(); c.roundRect(rx + 6, ry + 6, bw, bh, r); c.fill();
    c.fillStyle = bg;
    c.beginPath(); c.roundRect(rx, ry, bw, bh, r); c.fill(); c.stroke();
    const td = layer.tailDir || (style === 'banner' || style === 'factBox' ? 'none' : 'bl');
    if (style === 'speech' && td !== 'none') {
      const sx = td.includes('r') ? 1 : -1, sy = td.includes('t') ? -1 : 1;
      const bx1 = sx * bw * 0.14, bx2 = sx * bw * 0.30, by = sy * (bh * 0.5 - 2);
      c.beginPath(); c.moveTo(bx1, by); c.lineTo(sx * bw * 0.38, sy * (bh * 0.5 + 30)); c.lineTo(bx2, by); c.closePath(); c.fill();
      c.beginPath(); c.moveTo(bx1, by); c.lineTo(sx * bw * 0.38, sy * (bh * 0.5 + 30)); c.lineTo(bx2, by); c.stroke();
    }
  }

  c.fillStyle = fg;
  const startY = -((lines.length - 1) * lh) / 2;
  lines.forEach((ln, i) => c.fillText(ln, 0, startY + i * lh));
  c.restore();
};

function drawTimeCoverOverlay(c, W, H, tMs, cfg = {}) {
  const part = cfg.part || 'all';
  const slamIn = Number(cfg.slamInMs || 0);
  const dt = tMs - slamIn;
  if (dt < 0) return;

  c.save();
  if (dt < 180) {
    const u = dt / 180;
    const sc = 1.24 - 0.24 * (1 - Math.pow(1 - u, 2));
    if (part === 'all' || part === 'back') {
      c.fillStyle = `rgba(255,255,255,${(0.38 * (1 - u)).toFixed(3)})`;
      c.fillRect(0, 0, W, H);
    }
    c.translate(W / 2, H / 2);
    c.scale(sc, sc);
    c.translate(-W / 2, -H / 2);
  }

  const border = Math.max(24, Math.round(W * 0.044));
  const red = '#D71920', ink = '#141418', cream = '#FFF6E5';

  if (part === 'all' || part === 'back') {
    c.fillStyle = red;
    c.fillRect(0, 0, W, border);
    c.fillRect(0, H - border, W, border);
    c.fillRect(0, 0, border, H);
    c.fillRect(W - border, 0, border, H);
    c.strokeStyle = '#FFFFFF'; c.lineWidth = Math.max(3, border / 10);
    c.strokeRect(border, border, W - border * 2, H - border * 2);

    const hdrY = border + H * 0.018;
    c.fillStyle = ink;
    c.fillRect(border + 18, hdrY - 6, W - border * 2 - 36, W * 0.042);
    c.fillStyle = '#FFD84D';
    c.font = `800 ${Math.round(W * 0.021)}px "Arial Black", sans-serif`;
    c.textAlign = 'center'; c.textBaseline = 'middle';
    c.fillText(cfg.header || 'DECEMBER 2026  ·  THE FREDERIKSBERG EDITION  ·  VOL. 50', W / 2, hdrY + W * 0.014);

    c.font = `900 ${Math.round(W * 0.23)}px Georgia, "Times New Roman", serif`;
    const mastY = border + H * 0.135;
    c.fillStyle = ink; c.fillText('TIME', W / 2 + 4, mastY + 4);
    c.strokeStyle = '#FFFFFF'; c.lineWidth = 4; c.strokeText('TIME', W / 2, mastY);
    c.fillStyle = red; c.fillText('TIME', W / 2, mastY);
  }

  if (part === 'all' || part === 'front') {
    const callouts = cfg.callouts || ['50 YEARS IN BETA'];
    c.font = `800 ${Math.round(W * 0.025)}px Arial, sans-serif`;
    c.textAlign = 'center'; c.textBaseline = 'middle';
    callouts.forEach((txt, idx) => {
      const by = H * 0.34 + idx * H * 0.062;
      const tw = c.measureText(txt).width;
      const bx2 = W - border - 26, bx1 = bx2 - tw - 28;
      c.fillStyle = ink; c.fillRect(bx1 + 4, by + 4, bx2 - bx1, 40);
      c.fillStyle = cream; c.strokeStyle = ink; c.lineWidth = 3;
      c.fillRect(bx1, by, bx2 - bx1, 40); c.strokeRect(bx1, by, bx2 - bx1, 40);
      c.fillStyle = ink; c.fillText(txt, (bx1 + bx2) / 2, by + 20);
    });

    const banY2 = H - border - H * 0.175, banH = H * 0.105, banY1 = banY2 - banH;
    c.fillStyle = ink; c.fillRect(border + 22, banY1 + 6, W - border * 2 - 38, banH);
    c.fillStyle = red; c.strokeStyle = ink; c.lineWidth = 5;
    c.fillRect(border + 18, banY1, W - border * 2 - 40, banH);
    c.strokeRect(border + 18, banY1, W - border * 2 - 40, banH);
    c.font = `900 ${Math.round(W * 0.072)}px Impact, "Arial Black", sans-serif`;
    c.fillStyle = '#FFFFFF'; c.strokeStyle = ink; c.lineWidth = 4;
    c.strokeText(cfg.banner || 'MAN OF THE YEAR 2026', W / 2, banY1 + banH * 0.40);
    c.fillText(cfg.banner || 'MAN OF THE YEAR 2026', W / 2, banY1 + banH * 0.40);
    c.font = `700 ${Math.round(W * 0.029)}px Arial, sans-serif`;
    c.fillStyle = '#FFD84D';
    c.fillText(cfg.subline || 'Still optimising everything.', W / 2, banY1 + banH * 0.78);

    const bcX = border + 26, bcY = banY2 + 18, bcW = W * 0.24, bcH = H * 0.058;
    c.fillStyle = '#FFFFFF'; c.strokeStyle = ink; c.lineWidth = 3;
    c.fillRect(bcX, bcY, bcW, bcH); c.strokeRect(bcX, bcY, bcW, bcH);
    c.fillStyle = ink;
    for (let bx = bcX + 10; bx < bcX + bcW - 14; bx += 7) {
      c.fillRect(bx, bcY + 8, (bx % 3 === 0 ? 4 : 2), bcH - 22);
    }
    c.font = `700 ${Math.round(W * 0.018)}px monospace`;
    c.fillText('18-02-1976', bcX + bcW / 2, bcY + bcH - 11);

    const nx = bcX + bcW + 22;
    const nextTxt = cfg.nextIssue || 'NEXT ISSUE: TUSCANY · MAY 16, 2027';
    c.font = `700 ${Math.round(W * 0.021)}px monospace`;
    const ntw = c.measureText(nextTxt).width;
    c.fillStyle = ink; c.strokeStyle = '#FFFFFF'; c.lineWidth = 2;
    c.fillRect(nx, bcY + 12, ntw + 22, 40); c.strokeRect(nx, bcY + 12, ntw + 22, 40);
    c.fillStyle = cream; c.textAlign = 'left';
    c.fillText(nextTxt, nx + 11, bcY + 32);
  }
  c.restore();
}

/* === Reusable Multi-Aspect Multiplane Renderer (used by BOTH Scene Studio & Storyboard Film!) === */
window.renderSceneObject = function renderSceneObject(c, rawSc, tMs, opts = {}) {
  const sc = window.resolveSceneTake ? window.resolveSceneTake(rawSc) : rawSc;
  if (!sc) return;
  const W = Number(sc.width || 1280);
  const H = Number(sc.height || 720);
  const outW = Number(opts.targetW || W);
  const outH = Number(opts.targetH || H);
  const useCam = opts.useCamera !== undefined ? opts.useCamera : true;
  const showEasterEggs = opts.showEasterEggs !== undefined ? opts.showEasterEggs : sceneState.opts.easterEggs;
  const styleMode = sc.styleMode || (sc.aspect === '9:16' ? 'spiderverse' : 'classic');
  const isRealism = styleMode === 'realism';

  c.save();
  c.clearRect(0, 0, outW, outH);
  c.fillStyle = isRealism ? '#18181c' : (styleMode === 'spiderverse' ? '#FFF6E5' : '#0d1522');
  c.fillRect(0, 0, outW, outH);

  if (outW !== W || outH !== H) {
    const scale = Math.max(outW / W, outH / H);
    c.translate((outW - W * scale) / 2, (outH - H * scale) / 2);
    c.scale(scale, scale);
  }

  const camCfg = sc.camera || {};
  const cam = useCam
    ? evalKeyframes(camCfg.keyframes, tMs, { x: 0, y: 0, zoom: 1.0 })
    : { x: 0, y: 0, zoom: 1.0 };
  const fx = sc.fx || {};
  let bassPulse = 0, shakeX = 0, shakeY = 0, camRot = 0;
  if (useCam && fx.handheld) {
    const hh = typeof fx.handheld === 'object' ? fx.handheld : { ampPx: 6, freqHz: 0.35, rotDeg: 0.35 };
    if (hh.enabled !== false) {
      const ts = tMs / 1000, w = Number(hh.freqHz || 0.35) * Math.PI * 2;
      const ampPx = Number(hh.ampPx ?? hh.amp ?? 6);
      shakeX += ampPx * (0.65 * Math.sin(ts * w) + 0.35 * Math.cos(ts * w * 1.73 + 1.1));
      shakeY += ampPx * (0.70 * Math.cos(ts * w * 0.89 + 0.4) + 0.30 * Math.sin(ts * w * 2.13));
      camRot += Number(hh.rotDeg ?? 0.35) * Math.sin(ts * w * 0.67 + 0.9);
    }
  }
  if (!isRealism && useCam) {
    const bp = Number(fx.bassPulse || 0);
    const hits = fx.beatHitMs || fx.cmykHitMs || [];
    if (bp > 0 && hits.length) {
      for (const hb of hits) {
        const dt = tMs - Number(hb);
        if (dt >= 0 && dt < 200) bassPulse = Math.max(bassPulse, bp * (1 - dt / 200));
      }
    }
    for (const sh of fx.shakeHits || []) {
      const dt = tMs - Number(sh.t || -999), dur = Number(sh.durationMs || 220);
      if (dt >= 0 && dt < dur) {
        const amp = Number(sh.amp || 14) * (1 - dt / dur);
        shakeX += Math.sin(dt * 0.27) * amp;
        shakeY += Math.cos(dt * 0.34) * amp * 0.75;
      }
    }
  }
  const pivX = W * Number(camCfg.focalX ?? 0.5);
  const pivY = H * Number(camCfg.focalY ?? 0.5);

  function drawSpeedLinesIfNeeded() {
    if (!isRealism && Number(fx.speedLines || 0) > 0.01) {
      const inten = Number(fx.speedLines);
      const n = Math.round(22 + inten * 42);
      const minR = Math.min(W, H) * (0.44 - Math.min(0.18, inten * 0.16));
      const maxR = Math.hypot(W, H) * 0.72;
      c.save();
      for (let i = 0; i < n; i++) {
        const ang = (i / n) * Math.PI * 2 + Math.sin(i * 3.1 + Math.floor(tMs / 80)) * 0.04;
        c.strokeStyle = i % 6 === 0 ? 'rgba(56,217,245,0.65)' : i % 7 === 0 ? 'rgba(255,77,90,0.6)' : 'rgba(20,20,24,0.72)';
        c.lineWidth = 3 + (i % 3) * 2;
        c.beginPath();
        c.moveTo(pivX + Math.cos(ang) * minR, pivY + Math.sin(ang) * minR);
        c.lineTo(pivX + Math.cos(ang) * maxR, pivY + Math.sin(ang) * maxR);
        c.stroke();
      }
      c.restore();
    }
  }
  let speedLinesDrawn = false;

  for (const layer of sc.layers || []) {
    if (layer.visible === false) continue;
    if (!showEasterEggs && layer.role === 'easterEgg') continue;
    if (layer.inMs != null && tMs < Number(layer.inMs)) continue;
    if (layer.outMs != null && tMs > Number(layer.outMs)) continue;

    if (!speedLinesDrawn && layer.type === 'vectorOverlay') {
      drawSpeedLinesIfNeeded();
      speedLinesDrawn = true;
    }

    const sfps = Number(layer.steppedFps || 0);
    const tLayer = (!isRealism && sfps > 0) ? Math.floor(tMs / (1000 / sfps)) * (1000 / sfps) : tMs;

    const p = Number(layer.parallax ?? 1.0);
    const tr = evalLayerWorld(layer, tLayer, sc);
    let brSx = 1, brSy = 1;
    if (layer.breathing) {
      const br = typeof layer.breathing === 'object' ? layer.breathing : { amp: 0.022, freqHz: 0.36 };
      const ph = ((tLayer + Number(br.phaseMs || 0)) / 1000) * Number(br.freqHz || 0.36) * Math.PI * 2;
      const s = Math.sin(ph), amp = Number(br.amp || 0.022);
      brSx = 1 - s * amp * 0.55; brSy = 1 + s * amp;
    }
    const pivLx = Number(layer.pivotX ?? 0.5), pivLy = Number(layer.pivotY ?? 0.5);

    c.save();
    c.globalAlpha = (layer.opacity ?? 1.0) * (tr.opacity ?? 1.0);
    const bm = String(layer.blendMode || 'normal');
    if (bm && bm !== 'normal') {
      c.globalCompositeOperation = bm === 'soft_light' ? 'soft-light' : bm;
    }

    const effZoom = cam.zoom + bassPulse * (0.4 + 0.6 * p);
    const z = 1 + (effZoom - 1) * (0.45 + 0.55 * p);
    c.translate(pivX + shakeX * p, pivY + shakeY * p);
    if (Math.abs(camRot) > 0.005) c.rotate((camRot * p * Math.PI) / 180);
    c.scale(z, z);
    c.translate(-pivX - cam.x * p, -pivY - cam.y * p);

    c.translate(tr.x, tr.y);
    c.rotate((tr.rot || 0) * Math.PI / 180);
    c.scale((layer.flipX ? -1 : 1) * tr.scale * (tr.scaleX ?? 1) * brSx, tr.scale * (tr.scaleY ?? 1) * brSy);

    if (layer.type === 'bubble') {
      window.drawBubbleLayer(c, layer, tMs);
    } else if (layer.type === 'particles') {
      const cfg = layer.config || layer;
      const cnt = Math.min(90, Number(cfg.count || 30));
      const ts = tLayer / 1000;
      c.restore();
      c.save();
      c.fillStyle = cfg.preset === 'embers' ? 'rgba(255,175,60,0.65)' : cfg.preset === 'steam' ? 'rgba(255,248,236,0.35)' : 'rgba(255,238,175,0.55)';
      for (let i = 0; i < cnt; i++) {
        const px = (((i * 197) + ts * 18) % W + W) % W;
        const py = (((i * 283) - ts * 32) % H + H) % H;
        c.beginPath(); c.arc(px, py, 2 + (i % 3), 0, Math.PI * 2); c.fill();
      }
    } else if (layer.type === 'eyeBlink') {
      const iv = Math.max(900, Number(layer.intervalMs || 3400));
      const bd = Math.max(60, Math.min(400, Number(layer.blinkDurMs || 135)));
      const seed = Number(layer.seed || 7);
      const cyc = Math.floor(tLayer / iv);
      const jit = ((Math.sin((cyc + 1) * 12.9898 + seed * 78.233) * 0.5 + 0.5) * 0.45 + 0.25) * iv;
      const dt = tLayer - (cyc * iv + jit);
      if (tLayer >= 180 && dt >= 0 && dt <= bd) {
        const ew = Number(layer.eyeWidth || 100);
        c.strokeStyle = '#141418'; c.fillStyle = layer.skinColor || '#E6B998'; c.lineWidth = 3;
        [-0.23, 0.23].forEach(ox => {
          c.beginPath(); c.ellipse(ew * ox, 0, ew * 0.14, 6, 0, 0, Math.PI * 2); c.fill(); c.stroke();
        });
      }
    } else if (layer.type === 'mouth') {
      const cues = layer.cues || [];
      let vis = 'X';
      const lm = Math.max(0, tLayer - Number(layer.inMs || 0));
      for (const q of cues) { if (Number(q.tMs || 0) <= lm) vis = q.viseme || 'X'; else break; }
      const ms = Number(layer.mouthSize || 110);
      c.lineWidth = 4; c.strokeStyle = '#141418'; c.fillStyle = (vis === 'X' || vis === 'A') ? '#141418' : '#3B0D14';
      c.beginPath();
      if (vis === 'X' || vis === 'A') { c.moveTo(-ms * 0.28, 0); c.lineTo(ms * 0.28, 0); c.stroke(); }
      else { c.ellipse(0, 0, ms * 0.3, ms * (vis === 'D' ? 0.34 : 0.2), 0, 0, Math.PI * 2); c.fill(); c.stroke(); }
    } else if (layer.type === 'inkPath') {
      c.restore();
      const rawPts = layer.points || [];
      if (rawPts.length >= 2) {
        const isNorm = rawPts.every(q => q[0] <= 1.5 && q[1] <= 1.5);
        const pts = rawPts.map(q => [isNorm ? q[0] * W : q[0], isNorm ? q[1] * H : q[1]]);
        const s0 = Number(layer.drawStartMs ?? layer.inMs ?? 0);
        const e0 = Number(layer.drawEndMs ?? s0 + 1500);
        const u = e0 <= s0 ? (tLayer >= s0 ? 1 : 0) : Math.max(0, Math.min(1, (tLayer - s0) / (e0 - s0)));
        if (u > 0.01) {
          c.save();
          c.strokeStyle = layer.color || '#B83B2A';
          c.lineWidth = Number(layer.width || 8);
          c.lineCap = 'round';
          c.lineJoin = 'round';
          const maxI = Math.max(1, Math.floor((pts.length - 1) * u));
          c.beginPath();
          c.moveTo(pts[0][0], pts[0][1]);
          for (let i = 1; i <= maxI; i++) c.lineTo(pts[i][0], pts[i][1]);
          c.stroke();
          c.restore();
        }
      }
      continue;
    } else if (layer.type === 'titleCard') {
      c.restore();
      const txt = layer.title || layer.caption || '';
      if (txt) {
        c.save();
        c.font = `bold ${layer.title ? Math.round(W * 0.056) : Math.round(W * 0.034)}px Georgia, serif`;
        c.textAlign = 'center';
        const ty = layer.textPosition === 'top' ? 210 : H - 410;
        const tw = c.measureText(txt).width + 48;
        c.fillStyle = 'rgba(252,246,234,0.86)';
        c.fillRect(W / 2 - tw / 2, ty - 42, tw, layer.title ? 82 : 56);
        c.fillStyle = '#1e1a16';
        c.fillText(txt, W / 2, ty);
        c.restore();
      }
      continue;
    } else if (layer.type === 'vectorOverlay') {
      c.restore();
      if ((layer.preset || 'time_cover') === 'time_cover') {
        drawTimeCoverOverlay(c, W, H, tMs, layer.config || {});
      }
      continue;
    } else if (layer.type === 'video') {
      const vid = sceneState.assetImgs.get(`${sc.id}/${layer.file}`);
      if (vid && vid.tagName === 'VIDEO' && vid.readyState >= 2 && vid.videoWidth) {
        const rate = Number(layer.playbackRate || 1.0);
        const trimSec = Number(layer.trimStartMs || 0) / 1000.0;
        const inSec = Number(layer.inMs || 0) / 1000.0;
        let vRawMs = Math.max(0, tLayer - Number(layer.inMs || 0));
        const ff = layer.freezeFrame;
        if (ff && ff.holdMs > 0) {
          const atMs = Number(ff.atMs || 0), holdMs = Number(ff.holdMs || 0);
          if (vRawMs >= atMs && vRawMs < atMs + holdMs) vRawMs = atMs;
          else if (vRawMs >= atMs + holdMs) vRawMs -= holdMs;
        }
        let tSec = Math.max(0, (vRawMs / 1000.0) + trimSec) * rate;
        if (layer.loop !== false && vid.duration > 0) tSec = tSec % vid.duration;
        if (Math.abs((vid.currentTime || 0) - tSec) > 0.08 && !vid.seeking) {
          try { vid.currentTime = tSec; } catch (_) {}
        }
        const vw = layer.targetW || vid.videoWidth, vh = layer.targetH || vid.videoHeight;
        try { c.drawImage(vid, -vw / 2, -vh / 2, vw, vh); } catch (_) {}
      }
    } else if (layer.type === 'image') {
      const im = sceneState.assetImgs.get(`${sc.id}/${layer.file}`);
      if (im && im.complete && im.naturalWidth) {
        const iw = im.naturalWidth, ih = im.naturalHeight;
        if (layer.fit === 'cover') {
          c.restore();
          c.save();
          const scCover = Math.max(W / iw, H / ih);
          const dw = iw * scCover, dh = ih * scCover;
          c.drawImage(im, (W - dw) / 2, (H - dh) / 2, dw, dh);
        } else {
          const ox = -iw * pivLx, oy = -ih * pivLy;
          const clipB = Number(layer.clipBottom || 0);
          if (clipB > 0) {
            const visH = ih * (1 - clipB);
            c.drawImage(im, 0, 0, iw, visH, ox, oy, iw, visH);
          } else {
            c.drawImage(im, ox, oy, iw, ih);
          }
        }
      }
    } else if (layer.type === 'character') {
      const clips = layer.actionClips || [];
      const activeClip = clips.find(cl => tLayer >= cl.startMs && tLayer <= cl.endMs) || clips[clips.length - 1];
      if (activeClip) {
        const adata = sceneState.actionData.get(`${layer.charId}/${activeClip.actionId}`);
        if (adata) {
          const phaseOff = Number(layer.loopPhaseOffset || activeClip.loopPhaseOffset || 0);
          const f = pickActionFrame(adata, tLayer - activeClip.startMs, activeClip.speed, activeClip.loop, phaseOff);
          if (f) {
            const url = f.url || `/api/characters/${layer.charId}/actions/${activeClip.actionId}/frames/${encodeURIComponent(f.file)}`;
            const fim = sceneState.actionImgs.get(url);
            if (fim && fim.complete) {
              const fw = adata.canvasW || 440, fh = adata.canvasH || 620, gy = adata.groundY || 592;
              const fox = Number(f.offsetX || 0), foy = Number(f.offsetY || 0), fsc = Number(f.scale || 1.0);
              const frot = (Number(f.rotation || 0) * Math.PI) / 180;
              c.save();
              c.translate(fox, foy);
              c.rotate(frot);
              c.scale(fsc, fsc);
              c.drawImage(fim, -fw / 2, -gy, fw, fh);
              c.restore();
            }
          }
        }
      }
    }
    c.restore();
  }

  // Ink speed lines in Spider-Verse mode (if not already drawn before vectorOverlay)
  if (!speedLinesDrawn) drawSpeedLinesIfNeeded();
  c.restore();
};

window.drawIgSafeZones = function drawIgSafeZones(c, W, H, layers = [], tMs = 0) {
  const topH = Math.round(H * (150 / 1920));
  const botH = Math.round(H * (320 / 1920));
  const rightW = Math.round(W * (120 / 1080));
  c.save();
  c.fillStyle = 'rgba(255, 77, 90, 0.16)';
  c.fillRect(0, 0, W, topH);
  c.fillRect(0, H - botH, W, botH);
  c.fillRect(W - rightW, topH, rightW, H - topH - botH);
  c.strokeStyle = 'rgba(255, 77, 90, 0.85)';
  c.lineWidth = 2;
  c.setLineDash([8, 6]);
  c.strokeRect(1, 1, W - 2, topH);
  c.strokeRect(1, H - botH, W - 2, botH - 1);
  c.strokeRect(W - rightW, topH, rightW - 1, H - topH - botH);
  c.setLineDash([]);
  c.fillStyle = 'rgba(255,255,255,0.88)';
  c.font = '700 22px sans-serif';
  c.fillText('IG TOP DANGER (~150px)', 24, 38);
  c.fillText('IG CAPTION / NAV DANGER (~320px)', 24, H - botH + 36);

  // Detect active bubble overlap with danger zones
  const warnings = [];
  for (const l of layers) {
    if (l.visible === false || l.type !== 'bubble') continue;
    if (l.inMs != null && tMs < Number(l.inMs)) continue;
    if (l.outMs != null && tMs > Number(l.outMs)) continue;
    const tr = evalKeyframes(l.keyframes, tMs, { x: W / 2, y: H / 2 });
    const halfH = 55;
    const halfW = Math.min(Number(l.maxWidth || 420), 480) * 0.45;
    if (tr.y - halfH < topH || tr.y + halfH > H - botH || tr.x + halfW > W - rightW) {
      warnings.push(l.name || 'Bubble');
    }
  }
  c.restore();
  return warnings;
};

function checkReadingSpeed(layer, sc) {
  if (!layer || layer.type !== 'bubble') return null;
  const words = String(layer.text || '').trim().split(/\s+/).filter(Boolean).length;
  const inMs = Number(layer.inMs || 0);
  const outMs = layer.outMs != null ? Number(layer.outMs) : Number(sc?.durationMs || 5000);
  const durS = (outMs - inMs) / 1000;
  if (words > 8 && durS < 2.2) return `Reading speed warning: ${words} words in ${durS.toFixed(1)}s (>8 words & <2.2s)`;
  if (words > 8) return `Long bubble: ${words} words (aim for <= 8 words)`;
  if (durS < 2.2 && layer.bubbleStyle !== 'comicSfx' && layer.bubbleStyle !== 'badge') {
    return `Short hold: ${durS.toFixed(1)}s (aim for >= 2.2s)`;
  }
  return null;
}

function renderSceneTo(c, tMs, forExport = false) {
  const sc = sceneState.scene;
  if (!sc) return;
  const W = Number(sc.width || 1280);
  const H = Number(sc.height || 720);
  const useCam = forExport || sceneState.opts.camera;
  window.renderSceneObject(c, sc, tMs, { useCamera: useCam });

  const cam = useCam
    ? evalKeyframes(sc.camera?.keyframes, tMs, { x: 0, y: 0, zoom: 1.0 })
    : { x: 0, y: 0, zoom: 1.0 };

  // Motion Path & Parabolic Jump Curve overlay for selected layer (reflects timed parenting!)
  if (!forExport && sceneState.opts.path) {
    const sel = getSelectedLayer();
    if (sel && sel.keyframes && sel.keyframes.length > 0) {
      const p = Number(sel.parallax ?? 1.0);
      const z = 1 + (cam.zoom - 1) * (0.45 + 0.55 * p);
      c.save();
      c.translate(W / 2, H / 2);
      c.scale(z, z);
      c.translate(-W / 2 - cam.x * p, -H / 2 - cam.y * p);

      const dur = sc.durationMs || 7000;
      const sorted = [...sel.keyframes].sort((a, b) => a.t - b.t);
      const endT = sel.parent?.layerId ? dur : sorted[sorted.length - 1].t;
      if (sorted.length > 1 || sel.parent?.layerId) {
        c.strokeStyle = 'rgba(229, 154, 56, 0.9)';
        c.lineWidth = 2.5;
        c.setLineDash([7, 5]);
        c.beginPath();
        const samples = 72;
        for (let i = 0; i <= samples; i++) {
          const st = sorted[0].t + (endT - sorted[0].t) * (i / samples);
          const pt = evalLayerWorld(sel, st);
          if (i === 0) c.moveTo(pt.x, pt.y);
          else c.lineTo(pt.x, pt.y);
        }
        c.stroke();
        c.setLineDash([]);
      }

      // Keyframe diamonds on stage
      sel.keyframes.forEach(kf => {
        const wpt = evalLayerWorld(sel, kf.t);
        c.save();
        c.translate(wpt.x, wpt.y);
        c.rotate(Math.PI / 4);
        const near = Math.abs(kf.t - tMs) <= 90;
        c.fillStyle = near ? '#e06d53' : '#e59a38';
        c.strokeStyle = '#171410';
        c.lineWidth = 2;
        const sz = near ? 7 : 5.5;
        c.fillRect(-sz, -sz, sz * 2, sz * 2);
        c.strokeRect(-sz, -sz, sz * 2, sz * 2);
        c.restore();
      });

      // Current position handle
      const cur = evalLayerWorld(sel, tMs);
      c.beginPath();
      c.arc(cur.x, cur.y, 6, 0, Math.PI * 2);
      c.fillStyle = '#fff';
      c.fill();
      c.strokeStyle = '#e59a38';
      c.lineWidth = 2.5;
      c.stroke();
      c.restore();
    }
  }

  // Optional 16:9 action-safe frame guide
  if (!forExport && sceneState.opts.safe) {
    c.save();
    c.strokeStyle = 'rgba(255,255,255,0.28)';
    c.lineWidth = 1.5;
    c.setLineDash([6, 6]);
    c.strokeRect(W * 0.05, H * 0.05, W * 0.9, H * 0.9);
    c.restore();
  }

  // Instagram 9:16 Safe Zone Overlay + Overlap Warning
  if (!forExport && sceneState.opts.safeZones) {
    const eff = window.resolveSceneTake ? window.resolveSceneTake(sc) : sc;
    const overlapNames = window.drawIgSafeZones(c, W, H, eff.layers || [], tMs);
    const ws = $('sWarnStrip');
    if (ws) {
      if (overlapNames.length) {
        ws.textContent = `⚠ Safe Zone Overlap: ${overlapNames.join(', ')}`;
        ws.classList.remove('hidden');
      } else {
        ws.classList.add('hidden');
      }
    }
  } else if (!forExport && $('sWarnStrip')) {
    $('sWarnStrip').classList.add('hidden');
  }
}

function invalidateSmartPreview() {
  if (sceneState.smartTimer) {
    clearTimeout(sceneState.smartTimer);
    sceneState.smartTimer = null;
  }
  sceneState.smartFrame = null;
}

function smartPreviewKey(sid, tMs, ee, gpu, sub) {
  return `${sid}:${Math.round(tMs)}:${ee ? 1 : 0}:${gpu ? 1 : 0}:${sub ? 1 : 0}`;
}

function scheduleSmartPreview() {
  if (!sceneState.scene || sceneState.playing || !sceneState.opts.smartPreview || sceneState.dragging || sceneState.focalMode) return;
  const sid = sceneState.sceneId;
  const tRound = Math.round(sceneState.tMs);
  const ee = sceneState.opts.easterEggs !== false;
  const gpu = sceneState.opts.gpuPreview !== false;
  const sub = sceneState.opts.subtitles !== false;
  const key = smartPreviewKey(sid, tRound, ee, gpu, sub);
  if (sceneState.smartFrame && sceneState.smartFrame.key === key) return;
  if (sceneState.smartTimer) clearTimeout(sceneState.smartTimer);
  sceneState.smartTimer = setTimeout(() => {
    if (sceneState.playing || !sceneState.opts.smartPreview || sceneState.sceneId !== sid) return;
    if (Math.round(sceneState.tMs) !== tRound) return;
    const img = new Image();
    img.onload = () => {
      if (sceneState.sceneId === sid && Math.round(sceneState.tMs) === tRound && !sceneState.playing) {
        sceneState.smartFrame = { key, img };
      }
    };
    img.src = `/api/scenes/${encodeURIComponent(sid)}/preview.png?t=${tRound}&w=540&showEasterEggs=${ee ? 1 : 0}&gpu=${gpu ? 1 : 0}&showSubtitles=${sub ? 1 : 0}`;
  }, 180);
}

function sceneLoop(ts) {
  if (!sceneState.lastTs) sceneState.lastTs = ts;
  const dt = Math.min(ts - sceneState.lastTs, 64);
  sceneState.lastTs = ts;

  if (sceneState.active && sceneState.scene) {
    const dur = sceneState.scene.durationMs || 7000;
    if (sceneState.playing) {
      invalidateSmartPreview();
      sceneState.tMs = (sceneState.tMs + dt) % dur;
      $('sScrubSlider').value = Math.round(sceneState.tMs);
      updatePlayheadsOnly();
      updateSceneHud();
    }
    renderSceneTo(sCtx, sceneState.tMs, false);
    if (!sceneState.playing && sceneState.opts.smartPreview && !sceneState.dragging && !sceneState.focalMode
        && !sceneState.opts.safeZones && !sceneState.opts.safe && !sceneState.opts.path) {
      const ee = sceneState.opts.easterEggs !== false;
      const gpu = sceneState.opts.gpuPreview !== false;
      const sub = sceneState.opts.subtitles !== false;
      const key = smartPreviewKey(sceneState.sceneId, sceneState.tMs, ee, gpu, sub);
      if (sceneState.smartFrame && sceneState.smartFrame.key === key && sceneState.smartFrame.img.complete) {
        sCtx.drawImage(sceneState.smartFrame.img, 0, 0, sCanvas.width, sCanvas.height);
      } else {
        scheduleSmartPreview();
      }
    }
  }
  requestAnimationFrame(sceneLoop);
}
requestAnimationFrame(sceneLoop);

function updateSceneHud() {
  const sc = sceneState.scene;
  if (!sc) return;
  const sel = getSelectedLayer();
  $('sHudLayer').textContent = sel ? `Valgt lag: ${sel.name}` : 'Intet lag valgt';
  $('sHudTime').textContent = `${(sceneState.tMs / 1000).toFixed(2)}s / ${((sc.durationMs || 7000) / 1000).toFixed(2)}s`;
}

function updatePlayheadsOnly() {
  const dur = sceneState.scene?.durationMs || 7000;
  const pct = `${(sceneState.tMs / dur) * 100}%`;
  document.querySelectorAll('.track-playhead').forEach(el => { el.style.left = pct; });
}

/* === Left Sidebar: Scenes & Layer Stack === */
function filteredScenesList() {
  const pf = sceneState.projectFilter || '';
  if (!pf || !sceneState.projectsSummary) return sceneState.scenes;
  if (pf === '__unassigned__') {
    const u = new Set(sceneState.projectsSummary.unassignedSceneIds || []);
    return sceneState.scenes.filter(s => u.has(s.id));
  }
  const proj = (sceneState.projectsSummary.projects || []).find(p => p.id === pf);
  if (!proj) return sceneState.scenes;
  const order = new Map((proj.sceneIds || []).map((id, idx) => [id, idx]));
  return sceneState.scenes
    .filter(s => order.has(s.id))
    .sort((a, b) => (order.get(a.id) ?? 999) - (order.get(b.id) ?? 999));
}

function renderSceneList() {
  const list = $('sceneList');
  list.innerHTML = '';
  filteredScenesList().forEach(s => {
    const btn = document.createElement('button');
    btn.className = 'list-item' + (s.id === sceneState.sceneId ? ' active' : '');
    const asp = s.aspect || window.detectAspectKey(s.width, s.height);
    btn.innerHTML = `
      <div style="min-width:0;">
        <div class="list-item-title">${escapeHtml(s.name)}</div>
        <div class="list-item-meta">${escapeHtml(asp)} · ${Number(s.layerCount) || 0} lag · ${(s.durationMs / 1000).toFixed(1)}s</div>
      </div>
      ${s.openComments ? `<span class="badge badge-pin">${s.openComments} ✎</span>` : ''}
    `;
    btn.addEventListener('click', () => selectScene(s.id));
    list.appendChild(btn);
  });
}

function renderLayerStack() {
  const stack = $('layerStack');
  stack.innerHTML = '';
  const layers = sceneState.scene?.layers || [];
  for (let i = layers.length - 1; i >= 0; i--) {
    const l = layers[i];
    const row = document.createElement('div');
    row.className = 'layer-row' + (l.id === sceneState.selectedLayerId ? ' active' : '');
    const icon = l.type === 'character' ? '★' : (l.type === 'bubble' ? '💬' : '▧');
    const parentObj = l.parent?.layerId ? layers.find(x => x.id === l.parent.layerId) : null;
    const parentMeta = parentObj
      ? ` · 🔗 ${escapeHtml(parentObj.name)} (${((Number(l.parent.startMs) || 0) / 1000).toFixed(1)}s)`
      : '';
    const hasVis = (Number(l.inMs || 0) > 0) || (l.outMs != null);
    const visMeta = hasVis
      ? ` · ⏱ ${((Number(l.inMs) || 0) / 1000).toFixed(1)}–${l.outMs != null ? (Number(l.outMs) / 1000).toFixed(1) + 's' : 'slut'}`
      : '';
    row.innerHTML = `
      <div class="layer-row-left">
        <span style="color:var(--accent);">${icon}</span>
        <div style="min-width:0;">
          <div class="list-item-title" style="font-size:12px;">${escapeHtml(l.name)}</div>
          <div class="list-item-meta">${Number(l.parallax ?? 1).toFixed(2)}×${visMeta}${parentMeta}</div>
        </div>
      </div>
      <div class="layer-row-actions">
        <button class="icon-mini act-up" title="Flyt fremad (mod forgrund)">↑</button>
        <button class="icon-mini act-down" title="Flyt bagud (mod baggrund)">↓</button>
        <button class="icon-mini act-vis ${l.visible === false ? 'muted-off' : ''}" title="Vis/skjul">👁</button>
        <button class="icon-mini act-del" title="Slet lag" style="color:#f49b87;">✕</button>
      </div>
    `;
    row.addEventListener('click', () => {
      sceneState.selectedLayerId = l.id;
      renderLayerStack();
      renderMultiTrack();
      syncLayerInspector();
      updateSceneHud();
    });
    row.querySelector('.act-up').addEventListener('click', e => {
      e.stopPropagation();
      if (i < layers.length - 1) {
        pushSceneUndo();
        [layers[i], layers[i + 1]] = [layers[i + 1], layers[i]];
        renderLayerStack(); renderMultiTrack(); scheduleSceneSave();
      }
    });
    row.querySelector('.act-down').addEventListener('click', e => {
      e.stopPropagation();
      if (i > 0) {
        pushSceneUndo();
        [layers[i], layers[i - 1]] = [layers[i - 1], layers[i]];
        renderLayerStack(); renderMultiTrack(); scheduleSceneSave();
      }
    });
    row.querySelector('.act-vis').addEventListener('click', e => {
      e.stopPropagation();
      pushSceneUndo();
      l.visible = l.visible === false ? true : false;
      renderLayerStack(); scheduleSceneSave();
    });
    row.querySelector('.act-del').addEventListener('click', e => {
      e.stopPropagation();
      pushSceneUndo();
      layers.splice(i, 1);
      layers.forEach(other => {
        if (other.parent?.layerId === l.id) delete other.parent;
      });
      if (sceneState.selectedLayerId === l.id) sceneState.selectedLayerId = layers[0]?.id || null;
      renderLayerStack(); renderMultiTrack(); syncLayerInspector(); scheduleSceneSave();
    });
    stack.appendChild(row);
  }
}

/* === Multi-Track Timeline === */
function renderMultiTrack() {
  const wrap = $('multiTrack');
  wrap.innerHTML = '';
  const sc = sceneState.scene;
  if (!sc) return;
  const dur = sc.durationMs || 7000;

  function makeRow(labelText, isActive, onLabelClick, buildLane) {
    const row = document.createElement('div');
    row.className = 'track-row';
    const lbl = document.createElement('div');
    lbl.className = 'track-label' + (isActive ? ' active' : '');
    lbl.textContent = labelText;
    lbl.title = labelText;
    lbl.addEventListener('click', onLabelClick);

    const lane = document.createElement('div');
    lane.className = 'track-lane';
    lane.addEventListener('click', e => {
      const r = lane.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
      seekScene(frac * dur);
    });
    buildLane(lane);

    const ph = document.createElement('div');
    ph.className = 'track-playhead';
    ph.style.left = `${(sceneState.tMs / dur) * 100}%`;
    lane.appendChild(ph);

    row.appendChild(lbl);
    row.appendChild(lane);
    wrap.appendChild(row);
  }

  // Camera + Comment markers row
  makeRow('🎥 2D-Kamera', false, () => switchSceneTab('camera'), lane => {
    (sc.camera?.keyframes || []).forEach(kf => {
      const d = document.createElement('div');
      d.className = 'track-kf cam-kf';
      d.style.left = `${(kf.t / dur) * 100}%`;
      d.title = `Kamera ${(kf.t / 1000).toFixed(2)}s (zoom ${Math.round((kf.zoom || 1) * 100)}%)`;
      d.addEventListener('click', e => { e.stopPropagation(); seekScene(kf.t); switchSceneTab('camera'); });
      lane.appendChild(d);
    });
    (sc.comments || []).forEach((c, idx) => {
      const dot = document.createElement('div');
      dot.className = 'track-comment-dot';
      dot.style.left = `${(c.timeMs / dur) * 100}%`;
      dot.title = `#${idx + 1}: ${c.text}`;
      dot.addEventListener('click', e => { e.stopPropagation(); seekScene(c.timeMs); switchSceneTab('sreview'); });
      lane.appendChild(dot);
    });
  });

  // One track per layer (top foreground to bottom background)
  for (let i = sc.layers.length - 1; i >= 0; i--) {
    const l = sc.layers[i];
    makeRow(l.name, l.id === sceneState.selectedLayerId, () => {
      sceneState.selectedLayerId = l.id;
      renderLayerStack(); renderMultiTrack(); syncLayerInspector(); updateSceneHud();
    }, lane => {
      // v5: Render visibility span bar when layer has custom inMs / outMs (or is a speech bubble)
      const inT = Math.max(0, Number(l.inMs || 0));
      const outT = l.outMs != null ? Math.min(dur, Number(l.outMs)) : dur;
      if (l.type === 'bubble' || inT > 0 || l.outMs != null) {
        const vb = document.createElement('div');
        vb.className = 'track-vis-bar' + (l.type === 'bubble' ? ' bubble-vis' : '');
        vb.style.left = `${(inT / dur) * 100}%`;
        vb.style.width = `${Math.max(2, ((outT - inT) / dur) * 100)}%`;
        lane.appendChild(vb);
      }
      if (l.type === 'character') {
        (l.actionClips || []).forEach(cl => {
          const bar = document.createElement('div');
          bar.className = 'track-clip';
          bar.style.left = `${(cl.startMs / dur) * 100}%`;
          bar.style.width = `${Math.max(2, ((cl.endMs - cl.startMs) / dur) * 100)}%`;
          bar.textContent = cl.actionId;
          lane.appendChild(bar);
        });
      }
      (l.keyframes || []).forEach(kf => {
        const d = document.createElement('div');
        d.className = 'track-kf';
        d.style.left = `${(kf.t / dur) * 100}%`;
        d.title = `${l.name} @ ${(kf.t / 1000).toFixed(2)}s${kf.arc ? ` (Hop-bue ${kf.arc}px)` : ''}`;
        d.addEventListener('click', e => {
          e.stopPropagation();
          sceneState.selectedLayerId = l.id;
          seekScene(kf.t);
          renderLayerStack(); renderMultiTrack(); syncLayerInspector();
        });
        lane.appendChild(d);
      });
    });
  }
}

function seekScene(ms) {
  const dur = sceneState.scene?.durationMs || 7000;
  sceneState.playing = false;
  $('sBtnPlay').textContent = 'Afspil';
  invalidateSmartPreview();
  sceneState.tMs = Math.max(0, Math.min(dur, ms));
  $('sScrubSlider').value = Math.round(sceneState.tMs);
  updatePlayheadsOnly();
  updateSceneHud();
  syncLayerInspector();
  syncCameraInspector();
  renderScenePins();
  scheduleSmartPreview();
}

/* === Layer & Camera Inspector Sync === */
function syncLayerInspector() {
  const l = getSelectedLayer();
  if (!l) return;
  $('slTypeBadge').textContent = l.type === 'character' ? 'Character' : (l.type === 'bubble' ? 'Comic Bubble' : l.type === 'vectorOverlay' ? 'Vector Overlay' : 'Image');
  $('slName').value = l.name || '';
  $('slParallax').value = l.parallax ?? 1.0;
  $('slParallaxVal').textContent = `${Number(l.parallax ?? 1.0).toFixed(2)}×`;
  $('slOpacity').value = l.opacity ?? 1.0;
  $('slOpacityVal').textContent = `${Math.round((l.opacity ?? 1.0) * 100)}%`;
  if ($('slIsEasterEgg')) $('slIsEasterEgg').checked = l.role === 'easterEgg';
  if ($('slSteppedFps')) $('slSteppedFps').value = l.steppedFps || '';
  if ($('slPhaseOff')) $('slPhaseOff').value = l.loopPhaseOffset || '';

  // v5: Layer visibility (inMs / outMs)
  if ($('slInSec')) $('slInSec').value = ((Number(l.inMs) || 0) / 1000).toFixed(1);
  if ($('slOutSec')) $('slOutSec').value = l.outMs != null ? (Number(l.outMs) / 1000).toFixed(1) : '';

  $('slCharFlags').style.display = l.type === 'character' ? 'grid' : 'none';
  $('slClipsBox').style.display = l.type === 'character' ? 'flex' : 'none';
  $('slWaterBox').style.display = l.type === 'image' ? 'flex' : 'none';
  if ($('slBubbleBox')) $('slBubbleBox').style.display = l.type === 'bubble' ? 'flex' : 'none';

  if (l.type === 'character') {
    $('slFlipX').checked = !!l.flipX;
    $('slGlow').checked = l.glow !== false;
    renderActionClipsEditor(l);
  } else if (l.type === 'bubble') {
    $('slBubbleText').value = l.text || '';
    $('slBubbleStyle').value = l.bubbleStyle || 'speech';
    $('slBubbleTail').value = l.tailDir || 'bl';
    $('slBubbleSize').value = l.fontSize || 34;
    $('slBubbleSizeVal').textContent = `${l.fontSize || 34} px`;
    $('slBubbleWidth').value = l.maxWidth || 420;
    $('slBubbleWidthVal').textContent = `${l.maxWidth || 420} px`;
    $('slBubbleBg').value = l.bgColor || '#faf4e6';
    $('slBubbleFg').value = l.textColor || '#231b15';
    $('slBubblePop').checked = l.popAnim !== false;
    if ($('slReadWarnBadge')) {
      const rw = checkReadingSpeed(l, sceneState.scene);
      $('slReadWarnBadge').textContent = rw || '';
      $('slReadWarnBadge').classList.toggle('hidden', !rw);
    }
  } else {
    $('slClipB').value = l.clipBottom || 0;
    $('slClipBVal').textContent = `${Math.round((l.clipBottom || 0) * 100)}%`;
    $('slBobAmp').value = l.bob?.amp || 0;
    $('slBobAmpVal').textContent = `${l.bob?.amp || 0} px`;
    $('slBobFreq').value = l.bob?.freq || 1.6;
    $('slBobFreqVal').textContent = `${Number(l.bob?.freq || 1.6).toFixed(1)}`;
    $('slWaterReflect').checked = !!l.waterReflect;
    if ($('slBlendMode')) $('slBlendMode').value = l.blendMode || 'normal';
  }

  // v4: Populate Timed Layer Parenting controls
  const pSel = $('slParentLayer');
  const pStart = $('slParentStart');
  if (pSel && pStart) {
    pSel.innerHTML = '<option value="">Ingen (fri bevægelse)</option>';
    (sceneState.scene?.layers || []).forEach(other => {
      if (other.id !== l.id) {
        pSel.add(new Option(other.name, other.id));
      }
    });
    pSel.value = l.parent?.layerId || '';
    pStart.value = ((Number(l.parent?.startMs) || 0) / 1000).toFixed(1);
    pStart.disabled = !pSel.value;
  }

  const sc = sceneState.scene;
  const tr = evalKeyframes(l.keyframes, sceneState.tMs, { x: (sc?.width || 1280) / 2, y: (sc?.height || 720) / 2, scale: 1, rot: 0, arc: 0, ease: 'easeInOut' });
  $('slKfTime').textContent = `${(sceneState.tMs / 1000).toFixed(2)}s`;
  $('slX').value = Math.round(tr.x); $('slXVal').textContent = Math.round(tr.x);
  $('slY').value = Math.round(tr.y); $('slYVal').textContent = Math.round(tr.y);
  $('slScale').value = tr.scale; $('slScaleVal').textContent = `${Math.round(tr.scale * 100)}%`;
  $('slRot').value = tr.rot || 0; $('slRotVal').textContent = `${Number(tr.rot || 0).toFixed(1)}°`;
  $('slArc').value = tr.arc || 0; $('slArcVal').textContent = `${Math.round(tr.arc || 0)} px`;
  $('slEase').value = tr.ease || 'easeInOut';
}

function renderActionClipsEditor(layer) {
  const list = $('slClipsList');
  list.innerHTML = '';
  const charObj = (state.characters || []).find(c => c.id === layer.charId);
  const availActions = charObj ? charObj.actions : [];

  (layer.actionClips || []).forEach((cl, idx) => {
    const card = document.createElement('div');
    card.className = 'clip-editor-card';
    const opts = availActions.map(a => `<option value="${escapeHtml(a.id)}" ${a.id === cl.actionId ? 'selected' : ''}>${escapeHtml(a.name)}</option>`).join('');
    card.innerHTML = `
      <div style="display:flex;gap:6px;align-items:center;">
        <select class="select clip-act" style="padding:4px 6px;font-size:12px;">${opts}</select>
        <button class="btn btn-xs clip-del" style="color:#f49b87;">✕</button>
      </div>
      <div class="grid-3" style="font-size:11px;">
        <label>Start (s)<input class="input clip-start" type="number" step="0.1" value="${(cl.startMs / 1000).toFixed(1)}" style="padding:3px 5px;font-size:11.5px;" /></label>
        <label>Slut (s)<input class="input clip-end" type="number" step="0.1" value="${(cl.endMs / 1000).toFixed(1)}" style="padding:3px 5px;font-size:11.5px;" /></label>
        <label>Tempo<input class="input clip-spd" type="number" step="0.05" value="${cl.speed || 1.2}" style="padding:3px 5px;font-size:11.5px;" /></label>
      </div>
    `;
    card.querySelector('.clip-act').addEventListener('change', async e => {
      pushSceneUndo();
      cl.actionId = e.target.value;
      await preloadSceneResources(sceneState.scene);
      renderMultiTrack(); scheduleSceneSave();
    });
    card.querySelector('.clip-start').addEventListener('change', e => {
      pushSceneUndo();
      cl.startMs = Math.max(0, Math.round(parseFloat(e.target.value || 0) * 1000));
      renderMultiTrack(); scheduleSceneSave();
    });
    card.querySelector('.clip-end').addEventListener('change', e => {
      pushSceneUndo();
      cl.endMs = Math.max(cl.startMs + 200, Math.round(parseFloat(e.target.value || 1) * 1000));
      renderMultiTrack(); scheduleSceneSave();
    });
    card.querySelector('.clip-spd').addEventListener('change', e => {
      pushSceneUndo();
      cl.speed = Math.max(0.2, parseFloat(e.target.value || 1));
      scheduleSceneSave();
    });
    card.querySelector('.clip-del').addEventListener('click', () => {
      pushSceneUndo();
      layer.actionClips.splice(idx, 1);
      renderActionClipsEditor(layer); renderMultiTrack(); scheduleSceneSave();
    });
    list.appendChild(card);
  });
}

function syncCameraInspector() {
  const sc = sceneState.scene;
  if (!sc) return;
  const cam = evalKeyframes(sc.camera?.keyframes, sceneState.tMs, { x: 0, y: 0, zoom: 1 });
  $('camKfTime').textContent = `${(sceneState.tMs / 1000).toFixed(2)}s`;
  $('camX').value = Math.round(cam.x); $('camXVal').textContent = `${Math.round(cam.x)} px`;
  $('camY').value = Math.round(cam.y); $('camYVal').textContent = `${Math.round(cam.y)} px`;
  $('camZoom').value = cam.zoom; $('camZoomVal').textContent = `${Math.round(cam.zoom * 100)}%`;
  if ($('camFocalLabel')) {
    const fx = Number(sc.camera?.focalX ?? 0.5).toFixed(2);
    const fy = Number(sc.camera?.focalY ?? 0.5).toFixed(2);
    $('camFocalLabel').textContent = `${fx}, ${fy}`;
  }
}

/* === Scene Comments & Pins === */
function setScenePinMode(on) {
  sceneState.pinMode = on;
  $('sceneCanvasFrame').classList.toggle('pin-mode', on);
  $('scenePinBanner').classList.toggle('hidden', !on);
  $('btnPinMode').classList.toggle('btn-pin-active', on);
  if (on) {
    sceneState.playing = false;
    $('sBtnPlay').textContent = 'Afspil';
    switchSceneTab('sreview');
  }
}

function renderScenePins() {
  const layer = $('scenePinLayer');
  layer.innerHTML = '';
  if (!sceneState.opts.pins || !sceneState.scene) return;
  (sceneState.scene.comments || []).forEach((c, idx) => {
    // Show pins within +-700ms of current playhead so the viewport stays clean
    if (!c.pin || Math.abs(c.timeMs - sceneState.tMs) > 750) return;
    const pin = document.createElement('button');
    pin.className = 'canvas-pin' + (c.resolved ? ' resolved' : '') + (c.id === sceneState.selectedCommentId ? ' selected' : '');
    pin.style.left = `${c.pin.x * 100}%`;
    pin.style.top = `${c.pin.y * 100}%`;
    pin.textContent = String(idx + 1);
    pin.title = c.text;
    pin.addEventListener('click', e => {
      e.stopPropagation();
      sceneState.selectedCommentId = c.id;
      switchSceneTab('sreview');
      renderSceneComments();
    });
    layer.appendChild(pin);
  });
  if (sceneState.pendingPin) {
    const p = document.createElement('div');
    p.className = 'canvas-pin selected';
    p.style.left = `${sceneState.pendingPin.x * 100}%`;
    p.style.top = `${sceneState.pendingPin.y * 100}%`;
    p.textContent = '+';
    layer.appendChild(p);
  }
}

function renderSceneComments() {
  const list = $('sCommentsList');
  list.innerHTML = '';
  const all = sceneState.scene?.comments || [];
  $('sCommentCount').textContent = String(all.length);
  if (!all.length) {
    list.innerHTML = `<div class="small-muted">Ingen scene-noter endnu. Klik <strong>✎ Kommentér på billede</strong> for at sætte en nål direkte på scenen.</div>`;
    return;
  }
  all.forEach((c, idx) => {
    const card = document.createElement('div');
    card.className = 'comment-card' + (c.resolved ? ' resolved' : '');
    card.innerHTML = `
      <div class="comment-head">
        <span class="badge ${c.resolved ? 'badge-ok' : 'badge-pin'}">#${idx + 1} · ${(c.timeMs / 1000).toFixed(2)}s</span>
        <span class="small-muted">${c.resolved ? 'Løst ✓' : 'Åben'}</span>
      </div>
      <div style="font-size:12.5px;">${escapeHtml(c.text)}</div>
      <div class="comment-actions">
        <button class="btn btn-xs stog">${c.resolved ? 'Genåbn' : '✓ Løst'}</button>
        <button class="btn btn-xs sdel" style="margin-left:auto;color:#f49b87;">Slet</button>
      </div>
    `;
    card.addEventListener('click', () => {
      sceneState.selectedCommentId = c.id;
      seekScene(c.timeMs);
    });
    card.querySelector('.stog').addEventListener('click', e => {
      e.stopPropagation();
      pushSceneUndo();
      c.resolved = !c.resolved;
      renderSceneComments(); renderScenePins(); scheduleSceneSave();
    });
    card.querySelector('.sdel').addEventListener('click', e => {
      e.stopPropagation();
      pushSceneUndo();
      sceneState.scene.comments = all.filter(x => x.id !== c.id);
      renderSceneComments(); renderScenePins(); renderMultiTrack(); scheduleSceneSave();
    });
    list.appendChild(card);
  });
}

/* === Direct Canvas Dragging, Focal Point Click, Inline Bubble Edit & Pin Placement === */
function setFocalMode(on) {
  sceneState.focalMode = on;
  $('sceneCanvasFrame')?.classList.toggle('focal-mode', on);
  $('sFocalBanner')?.classList.toggle('hidden', !on);
  $('sBtnFocalMode')?.classList.toggle('btn-pin-active', on);
}

$('sceneCanvasFrame').addEventListener('mousedown', e => {
  if (e.target && e.target.id === 'inlineBubbleInput') return;
  const rect = $('sceneCanvasFrame').getBoundingClientRect();
  if (sceneState.focalMode && sceneState.scene) {
    const fx = Math.max(0.05, Math.min(0.95, (e.clientX - rect.left) / rect.width));
    const fy = Math.max(0.05, Math.min(0.95, (e.clientY - rect.top) / rect.height));
    pushSceneUndo();
    sceneState.scene.camera = sceneState.scene.camera || { keyframes: [] };
    sceneState.scene.camera.focalX = Number(fx.toFixed(3));
    sceneState.scene.camera.focalY = Number(fy.toFixed(3));
    setFocalMode(false);
    syncCameraInspector();
    scheduleSceneSave();
    toast(`Zoom focal point set (${fx.toFixed(2)}, ${fy.toFixed(2)}) 🎯`);
    return;
  }
  if (sceneState.pinMode) {
    const x = Math.max(0.03, Math.min(0.97, (e.clientX - rect.left) / rect.width));
    const y = Math.max(0.03, Math.min(0.97, (e.clientY - rect.top) / rect.height));
    sceneState.pendingPin = { x: Number(x.toFixed(3)), y: Number(y.toFixed(3)) };
    setScenePinMode(false);
    renderScenePins();
    const info = $('sPendingPinInfo');
    info.style.display = 'block';
    info.textContent = `📍 Pin dropped at ${(sceneState.tMs / 1000).toFixed(2)}s — write note & save!`;
    $('sCommentInput').focus();
    return;
  }

  const sel = getSelectedLayer();
  if (!sel || sceneState.scene?.locked) return;
  sceneState.playing = false;
  $('sBtnPlay').textContent = 'Play';
  sceneState.dragging = true;
  sceneState.dragMoved = false;
  $('sceneCanvasFrame').classList.add('dragging');
  const defCenter = { x: (sceneState.scene?.width || 1280) / 2, y: (sceneState.scene?.height || 720) / 2, scale: 1, rot: 0 };
  const cur = evalKeyframes(sel.keyframes, sceneState.tMs, defCenter);
  sceneState.dragStartClient = { x: e.clientX, y: e.clientY, rectW: rect.width, rectH: rect.height };
  sceneState.dragStartPos = { x: cur.x, y: cur.y };
});

window.addEventListener('mousemove', e => {
  if (!sceneState.dragging || !sceneState.active) return;
  const sel = getSelectedLayer();
  if (!sel) return;
  const sc = sceneState.scene;
  const dx = ((e.clientX - sceneState.dragStartClient.x) / sceneState.dragStartClient.rectW) * (sc.width || 1280);
  const dy = ((e.clientY - sceneState.dragStartClient.y) / sceneState.dragStartClient.rectH) * (sc.height || 720);
  if (!sceneState.dragMoved && (Math.abs(dx) > 1.5 || Math.abs(dy) > 1.5)) {
    sceneState.dragMoved = true;
    pushSceneUndo();
  }
  if (!sceneState.dragMoved) return;
  upsertKeyframe(sel.keyframes, sceneState.tMs, {
    x: Math.round(sceneState.dragStartPos.x + dx),
    y: Math.round(sceneState.dragStartPos.y + dy),
  }, { x: (sc?.width || 1280) / 2, y: (sc?.height || 720) / 2, scale: 1, rot: 0, arc: 0, ease: 'easeInOut' });
  syncLayerInspector();
});

window.addEventListener('mouseup', () => {
  if (!sceneState.dragging) return;
  sceneState.dragging = false;
  $('sceneCanvasFrame').classList.remove('dragging');
  if (sceneState.dragMoved) {
    renderMultiTrack();
    scheduleSceneSave();
  }
  sceneState.dragMoved = false;
});

/* === Scene UI Event Wiring === */
function switchSceneTab(tabName) {
  document.querySelectorAll('.s-tab-btn').forEach(b => b.classList.toggle('active', b.dataset.stab === tabName));
  document.querySelectorAll('.s-tab-pane').forEach(p => p.classList.toggle('active', p.id === `stab-${tabName}`));
}
document.querySelectorAll('.s-tab-btn').forEach(b => b.addEventListener('click', () => switchSceneTab(b.dataset.stab)));

$('sBtnPlay').addEventListener('click', () => {
  sceneState.playing = !sceneState.playing;
  $('sBtnPlay').textContent = sceneState.playing ? 'Pause' : 'Afspil';
  if (sceneState.playing) invalidateSmartPreview();
  else scheduleSmartPreview();
});
$('sBtnBack').addEventListener('click', () => seekScene(sceneState.tMs - 100));
$('sBtnFwd').addEventListener('click', () => seekScene(sceneState.tMs + 100));
$('sScrubSlider').addEventListener('input', e => seekScene(Number(e.target.value)));
$('sDurInput').addEventListener('change', e => {
  if (!sceneState.scene) return;
  pushSceneUndo();
  const ms = Math.max(2000, Math.round(parseFloat(e.target.value || 7) * 1000));
  sceneState.scene.durationMs = ms;
  $('sScrubSlider').max = ms;
  renderMultiTrack();
  scheduleSceneSave();
});

$('sOptCamera').addEventListener('change', e => sceneState.opts.camera = e.target.checked);
$('sOptPath').addEventListener('change', e => sceneState.opts.path = e.target.checked);
$('sOptPins').addEventListener('change', e => { sceneState.opts.pins = e.target.checked; renderScenePins(); });
$('sOptSafe').addEventListener('change', e => sceneState.opts.safe = e.target.checked);
$('sOptSafeZones')?.addEventListener('change', e => sceneState.opts.safeZones = e.target.checked);
$('sOptEasterEggs')?.addEventListener('change', e => {
  sceneState.opts.easterEggs = e.target.checked;
  invalidateSmartPreview();
  scheduleSmartPreview();
});
$('sOptSmartPreview')?.addEventListener('change', e => {
  sceneState.opts.smartPreview = e.target.checked;
  invalidateSmartPreview();
  if (e.target.checked) scheduleSmartPreview();
});
$('sOptGpuPreview')?.addEventListener('change', e => {
  sceneState.opts.gpuPreview = e.target.checked;
  invalidateSmartPreview();
  scheduleSmartPreview();
});
$('sOptSubtitles')?.addEventListener('change', e => {
  sceneState.opts.subtitles = e.target.checked;
  invalidateSmartPreview();
  scheduleSmartPreview();
});
$('sceneProjectFilter')?.addEventListener('change', e => {
  sceneState.projectFilter = e.target.value || '';
  renderSceneList();
});
$('sBtnFocalMode')?.addEventListener('click', () => setFocalMode(!sceneState.focalMode));

// Scene Lock & A/B Takes & Quick Render
$('sBtnLock')?.addEventListener('click', async () => {
  const sc = sceneState.scene;
  if (!sc) return;
  const nextLocked = !sc.locked;
  try {
    const res = await api(`/api/scenes/${sc.id}`, {
      method: 'PUT',
      body: JSON.stringify({ locked: nextLocked, force: true }),
    });
    sceneState.scene = res.scene;
    $('sBtnLock').textContent = nextLocked ? '🔒 Locked' : '🔓 Unlocked';
    $('sBtnLock').classList.toggle('btn-locked', nextLocked);
    const r = await api('/api/scenes');
    sceneState.scenes = r.scenes || [];
    renderSceneList();
    toast(nextLocked ? 'Scene locked (protected from batch edits)' : 'Scene unlocked');
  } catch (e) {
    toast('Lock error: ' + e.message);
  }
});

function syncSceneUiFromState(sc) {
  if (!sc) return;
  window.applyFrameAspect($('sceneCanvasFrame'), sCanvas, sc.width, sc.height);
  if ($('sFormatSelect')) $('sFormatSelect').value = sc.aspect || window.detectAspectKey(sc.width, sc.height);
  if ($('sDurInput')) $('sDurInput').value = ((Number(sc.durationMs) || 7000) / 1000).toFixed(1);
  if ($('sScrubSlider')) $('sScrubSlider').max = Number(sc.durationMs) || 7000;
  if ($('sBtnLock')) {
    $('sBtnLock').textContent = sc.locked ? '🔒 Locked' : '🔓 Unlocked';
    $('sBtnLock').classList.toggle('btn-locked', !!sc.locked);
  }
  if ($('sTakeSel')) {
    const sel = $('sTakeSel');
    const keys = Object.keys(sc.takes || {});
    sel.innerHTML = (keys.length ? keys : ['A', 'B']).map(k => `<option value="${escapeHtml(k)}">${escapeHtml(k)}</option>`).join('');
    sel.value = sc.activeTake || 'A';
  }
  if ($('sStyleMode')) $('sStyleMode').value = sc.styleMode || (sc.aspect === '9:16' ? 'spiderverse' : 'classic');
  if ($('sBassPulse')) {
    const bp = Number(sc.fx?.bassPulse || 0);
    $('sBassPulse').value = bp;
    if ($('sBassPulseVal')) $('sBassPulseVal').textContent = `${Math.round(bp * 100)}%`;
  }
  if ($('sSpeedLines')) {
    const sl = Number(sc.fx?.speedLines || 0);
    $('sSpeedLines').value = sl;
    if ($('sSpeedLinesVal')) $('sSpeedLinesVal').textContent = `${Math.round(sl * 100)}%`;
  }
}

$('sTakeSel')?.addEventListener('change', async e => {
  const sc = sceneState.scene;
  if (!sc) return;
  try {
    const res = await api(`/api/scenes/${sc.id}/takes`, {
      method: 'POST',
      body: JSON.stringify({ action: 'switch', take: e.target.value }),
    });
    sceneState.scene = res.scene;
    sceneState.undoStack = [];
    sceneState.redoStack = [];
    sceneState.lastUndoKey = null;
    if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
    syncSceneUiFromState(sceneState.scene);
    await window.preloadSceneResources(sceneState.scene);
    renderLayerStack(); renderMultiTrack(); syncLayerInspector(); syncCameraInspector();
    toast(`Switched to Take ${e.target.value}`);
  } catch (err) {
    e.target.value = sc.activeTake || 'A';
    toast(err.message);
  }
});

$('sBtnCloneTake')?.addEventListener('click', async () => {
  const sc = sceneState.scene;
  if (!sc) return;
  const from = sc.activeTake || 'A';
  const to = from === 'A' ? 'B' : 'A';
  try {
    const res = await api(`/api/scenes/${sc.id}/takes`, {
      method: 'POST',
      body: JSON.stringify({ action: 'clone', from, to }),
    });
    sceneState.scene = res.scene;
    sceneState.undoStack = [];
    sceneState.redoStack = [];
    sceneState.lastUndoKey = null;
    if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
    syncSceneUiFromState(sceneState.scene);
    await window.preloadSceneResources(sceneState.scene);
    renderLayerStack(); renderMultiTrack(); syncLayerInspector(); syncCameraInspector();
    toast(`Cloned Take ${from} -> Take ${to}`);
  } catch (err) {
    toast(err.message);
  }
});

$('sBtnQuickRender')?.addEventListener('click', async () => {
  const sc = sceneState.scene;
  if (!sc) return;
  toast(`Quick-rendering '${sc.name}' to MP4...`);
  try {
    const res = await api(`/api/scenes/${sc.id}/quick-render`, {
      method: 'POST',
      body: JSON.stringify({ showEasterEggs: sceneState.opts.easterEggs }),
    });
    if (res.downloadUrl) {
      const a = document.createElement('a');
      a.href = res.downloadUrl;
      a.download = res.filename || `quick_${sc.id}.mp4`;
      a.click();
    }
    toast(`Quick Render complete (${(res.durationMs / 1000).toFixed(1)}s MP4) ✓`);
  } catch (err) {
    toast('Quick Render failed: ' + err.message);
  }
});

// Inline Double-Click Bubble Text Edit on Canvas
$('sceneCanvasFrame')?.addEventListener('dblclick', e => {
  const sc = sceneState.scene;
  if (!sc || sc.locked) return;
  const eff = window.resolveSceneTake ? window.resolveSceneTake(sc) : sc;
  const rect = $('sceneCanvasFrame').getBoundingClientRect();
  const W = Number(eff.width || 1280), H = Number(eff.height || 720);
  const cx = ((e.clientX - rect.left) / rect.width) * W;
  const cy = ((e.clientY - rect.top) / rect.height) * H;
  const bubbles = (eff.layers || []).filter(l => l.type === 'bubble' && l.visible !== false && (l.inMs == null || sceneState.tMs >= l.inMs) && (l.outMs == null || sceneState.tMs <= l.outMs));
  let hit = null, bestDist = 260;
  for (const b of bubbles) {
    const pos = evalLayerWorld(b, sceneState.tMs, eff);
    const d = Math.hypot(pos.x - cx, pos.y - cy);
    if (d < bestDist) { bestDist = d; hit = { layer: b, pos }; }
  }
  if (!hit) return;
  sceneState.selectedLayerId = hit.layer.id;
  renderLayerStack(); syncLayerInspector();
  const inp = $('inlineBubbleInput');
  if (!inp) return;
  inp.value = hit.layer.text || '';
  inp.style.left = `${(hit.pos.x / W) * 100}%`;
  inp.style.top = `${(hit.pos.y / H) * 100}%`;
  inp.classList.remove('hidden');
  inp.focus();
  inp.select();
  const commit = () => {
    if (inp.classList.contains('hidden')) return;
    inp.classList.add('hidden');
    if (inp.value !== hit.layer.text) {
      pushSceneUndo();
      hit.layer.text = inp.value;
      syncLayerInspector();
      scheduleSceneSave();
    }
    inp.removeEventListener('blur', commit);
  };
  inp.addEventListener('blur', commit);
  inp.onkeydown = ke => {
    if (ke.key === 'Enter' && !ke.shiftKey) { ke.preventDefault(); commit(); }
    if (ke.key === 'Escape') { inp.classList.add('hidden'); }
  };
});

// Layer property editors
$('slName').addEventListener('input', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo('sl_name'); l.name = e.target.value; renderLayerStack(); renderMultiTrack(); scheduleSceneSave(); } });
$('slIsEasterEgg')?.addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); l.role = e.target.checked ? 'easterEgg' : 'main'; renderLayerStack(); scheduleSceneSave(); } });
$('slSteppedFps')?.addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); const v = parseInt(e.target.value || '0', 10); l.steppedFps = v > 0 ? v : null; scheduleSceneSave(); } });
$('slPhaseOff')?.addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); const v = parseInt(e.target.value || '0', 10); l.loopPhaseOffset = v > 0 ? v : 0; scheduleSceneSave(); } });
$('sStyleMode')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.styleMode = e.target.value; scheduleSceneSave(); } });
$('sBassPulse')?.addEventListener('input', e => { if (sceneState.scene) { pushSceneUndo('fx_bp'); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.bassPulse = parseFloat(e.target.value); if ($('sBassPulseVal')) $('sBassPulseVal').textContent = `${Math.round(sceneState.scene.fx.bassPulse * 100)}%`; scheduleSceneSave(); } });
$('sSpeedLines')?.addEventListener('input', e => { if (sceneState.scene) { pushSceneUndo('fx_sl'); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.speedLines = parseFloat(e.target.value); if ($('sSpeedLinesVal')) $('sSpeedLinesVal').textContent = `${Math.round(sceneState.scene.fx.speedLines * 100)}%`; scheduleSceneSave(); } });
$('sFxHandheld')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.handheld = e.target.checked ? { enabled: true, ampPx: 6, freqHz: 0.35 } : null; scheduleSceneSave(); } });
$('sFxDof')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.dof = e.target.checked ? { enabled: true, focusParallax: 1.0, strength: 6.5, maxBlur: 6.0 } : null; scheduleSceneSave(); } });
$('sFxLiveMatch')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.liveActionMatch = e.target.checked ? { enabled: true, strength: 0.42 } : null; scheduleSceneSave(); } });
$('sFxPaperTex')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.paperTexture = e.target.checked ? { strength: 0.18, mode: 'multiply' } : null; scheduleSceneSave(); } });
$('sFxAmbient')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.ambient = e.target.value ? { preset: e.target.value, count: 28, opacity: 0.65 } : null; scheduleSceneSave(); } });
$('sFxGrade')?.addEventListener('change', e => { if (sceneState.scene) { pushSceneUndo(); sceneState.scene.fx = sceneState.scene.fx || {}; sceneState.scene.fx.filmGrade = e.target.value ? { preset: e.target.value, grain: 0.028, vignette: 0.14 } : null; scheduleSceneSave(); } });
$('slParallax').addEventListener('input', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo('sl_par'); l.parallax = parseFloat(e.target.value); $('slParallaxVal').textContent = `${l.parallax.toFixed(2)}×`; renderLayerStack(); scheduleSceneSave(); } });
$('slOpacity').addEventListener('input', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo('sl_op'); l.opacity = parseFloat(e.target.value); $('slOpacityVal').textContent = `${Math.round(l.opacity * 100)}%`; scheduleSceneSave(); } });
$('slFlipX').addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); l.flipX = e.target.checked; scheduleSceneSave(); } });
$('slGlow').addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); l.glow = e.target.checked; scheduleSceneSave(); } });
$('slClipB').addEventListener('input', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo('sl_clip'); l.clipBottom = parseFloat(e.target.value); $('slClipBVal').textContent = `${Math.round(l.clipBottom * 100)}%`; scheduleSceneSave(); } });
$('slBobAmp').addEventListener('input', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo('sl_bamp'); l.bob = l.bob || {}; l.bob.amp = parseFloat(e.target.value); $('slBobAmpVal').textContent = `${l.bob.amp} px`; scheduleSceneSave(); } });
$('slBobFreq').addEventListener('input', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo('sl_bfrq'); l.bob = l.bob || {}; l.bob.freq = parseFloat(e.target.value); $('slBobFreqVal').textContent = `${l.bob.freq.toFixed(1)}`; scheduleSceneSave(); } });
$('slWaterReflect').addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); l.waterReflect = e.target.checked; scheduleSceneSave(); } });
$('slBlendMode')?.addEventListener('change', e => { const l = getSelectedLayer(); if (l) { pushSceneUndo(); l.blendMode = e.target.value; scheduleSceneSave(); } });

// v4: Timed Layer Parenting controls ("Fastgør til lag")
if ($('slParentLayer')) {
  $('slParentLayer').addEventListener('change', e => {
    const l = getSelectedLayer();
    if (!l) return;
    pushSceneUndo();
    const pid = e.target.value;
    if (!pid) {
      delete l.parent;
      toast(`Frigjorde '${l.name}' fra parent-lag`);
    } else {
      const startMs = l.parent?.startMs ?? Math.round(sceneState.tMs);
      l.parent = { layerId: pid, startMs };
      const pObj = (sceneState.scene?.layers || []).find(x => x.id === pid);
      toast(`Fastgjorde '${l.name}' til '${pObj?.name || pid}' fra ${(startMs / 1000).toFixed(1)}s 🔗`);
    }
    syncLayerInspector();
    renderLayerStack();
    scheduleSceneSave();
  });
}
if ($('slParentStart')) {
  $('slParentStart').addEventListener('change', e => {
    const l = getSelectedLayer();
    if (!l || !l.parent?.layerId) return;
    pushSceneUndo();
    l.parent.startMs = Math.max(0, Math.round(parseFloat(e.target.value || 0) * 1000));
    renderLayerStack();
    scheduleSceneSave();
  });
}
if ($('btnParentNow')) {
  $('btnParentNow').addEventListener('click', () => {
    const l = getSelectedLayer();
    if (!l) return;
    if (!l.parent?.layerId) {
      toast('Vælg først et lag i "Følg lag"-menuen.');
      return;
    }
    pushSceneUndo();
    l.parent.startMs = Math.round(sceneState.tMs);
    syncLayerInspector();
    renderLayerStack();
    scheduleSceneSave();
    toast(`Parenting starter nu ved ${(l.parent.startMs / 1000).toFixed(2)}s 🔗`);
  });
}

// Keyframe property editors
function bindLayerKf(id, key, parseFn, valId, fmt) {
  $(id).addEventListener('input', e => {
    const l = getSelectedLayer();
    if (!l) return;
    pushSceneUndo(`kf_${l.id}_${key}`);
    const v = parseFn(e.target);
    const sc = sceneState.scene;
    upsertKeyframe(l.keyframes, sceneState.tMs, { [key]: v }, { x: (sc?.width || 1280) / 2, y: (sc?.height || 720) / 2, scale: 1, rot: 0, arc: 0, ease: 'easeInOut' });
    if (valId) $(valId).textContent = fmt(v);
    renderMultiTrack();
    scheduleSceneSave();
  });
}

bindLayerKf('slX', 'x', el => parseFloat(el.value), 'slXVal', v => String(Math.round(v)));
bindLayerKf('slY', 'y', el => parseFloat(el.value), 'slYVal', v => String(Math.round(v)));
bindLayerKf('slScale', 'scale', el => parseFloat(el.value), 'slScaleVal', v => `${Math.round(v * 100)}%`);
bindLayerKf('slRot', 'rot', el => parseFloat(el.value), 'slRotVal', v => `${v.toFixed(1)}°`);
bindLayerKf('slArc', 'arc', el => parseFloat(el.value), 'slArcVal', v => `${Math.round(v)} px`);
bindLayerKf('slEase', 'ease', el => el.value, null, null);

function addCurrentLayerKf() {
  const l = getSelectedLayer();
  if (!l) return;
  pushSceneUndo();
  const sc = sceneState.scene;
  upsertKeyframe(l.keyframes, sceneState.tMs, {}, { x: (sc?.width || 1280) / 2, y: (sc?.height || 720) / 2, scale: 1, rot: 0, arc: 0, ease: 'easeInOut' });
  renderMultiTrack();
  scheduleSceneSave();
  toast(`Keyframe gemt for ${l.name} ved ${(sceneState.tMs / 1000).toFixed(2)}s`);
}
$('btnAddLayerKf').addEventListener('click', addCurrentLayerKf);
$('sBtnAddKfQuick').addEventListener('click', addCurrentLayerKf);
$('btnDelLayerKf').addEventListener('click', () => {
  const l = getSelectedLayer();
  if (!l || l.keyframes.length <= 1) { toast('Et lag skal have mindst 1 keyframe.'); return; }
  const idx = l.keyframes.findIndex(k => Math.abs(k.t - sceneState.tMs) <= 120);
  if (idx >= 0) {
    pushSceneUndo();
    l.keyframes.splice(idx, 1);
    renderMultiTrack(); syncLayerInspector(); scheduleSceneSave();
    toast('Keyframe slettet');
  } else toast('Flyt playhead til en keyframe-diamant (◆) for at slette den.');
});

// Add character action clip
$('btnAddActionClip').addEventListener('click', async () => {
  const l = getSelectedLayer();
  if (!l || l.type !== 'character') return;
  pushSceneUndo();
  const charObj = (state.characters || []).find(c => c.id === l.charId);
  const firstAct = charObj?.actions?.[0]?.id || 'step_present';
  l.actionClips = l.actionClips || [];
  const lastEnd = l.actionClips.length ? l.actionClips[l.actionClips.length - 1].endMs : 0;
  const dur = sceneState.scene.durationMs || 7000;
  l.actionClips.push({ startMs: Math.min(lastEnd, dur - 500), endMs: dur, actionId: firstAct, speed: 1.25, loop: true });
  await preloadSceneResources(sceneState.scene);
  renderActionClipsEditor(l); renderMultiTrack(); scheduleSceneSave();
});

// Camera keyframe editors
function bindCamKf(id, key, parseFn, valId, fmt) {
  $(id).addEventListener('input', e => {
    if (!sceneState.scene) return;
    pushSceneUndo(`cam_${key}`);
    sceneState.scene.camera = sceneState.scene.camera || { keyframes: [] };
    const v = parseFn(e.target);
    upsertKeyframe(sceneState.scene.camera.keyframes, sceneState.tMs, { [key]: v }, { x: 0, y: 0, zoom: 1, ease: 'easeInOut' });
    $(valId).textContent = fmt(v);
    renderMultiTrack(); scheduleSceneSave();
  });
}
bindCamKf('camX', 'x', el => parseFloat(el.value), 'camXVal', v => `${Math.round(v)} px`);
bindCamKf('camY', 'y', el => parseFloat(el.value), 'camYVal', v => `${Math.round(v)} px`);
bindCamKf('camZoom', 'zoom', el => parseFloat(el.value), 'camZoomVal', v => `${Math.round(v * 100)}%`);

$('btnAddCamKf').addEventListener('click', () => {
  if (!sceneState.scene) return;
  pushSceneUndo();
  sceneState.scene.camera = sceneState.scene.camera || { keyframes: [] };
  upsertKeyframe(sceneState.scene.camera.keyframes, sceneState.tMs, {}, { x: 0, y: 0, zoom: 1, ease: 'easeInOut' });
  renderMultiTrack(); scheduleSceneSave();
  toast('Kamera-keyframe gemt ✓');
});
$('btnDelCamKf').addEventListener('click', () => {
  const kfs = sceneState.scene?.camera?.keyframes || [];
  if (kfs.length <= 1) return;
  const idx = kfs.findIndex(k => Math.abs(k.t - sceneState.tMs) <= 120);
  if (idx >= 0) { pushSceneUndo(); kfs.splice(idx, 1); renderMultiTrack(); syncCameraInspector(); scheduleSceneSave(); }
});

// v5: Live Scene Aspect Format Switcher (9:16 Reels, 4:5 Feed, 1:1, 16:9)
if ($('sFormatSelect')) {
  $('sFormatSelect').addEventListener('change', e => {
    const sc = sceneState.scene;
    if (!sc) return;
    const preset = window.CEL_ASPECT_PRESETS[e.target.value];
    if (!preset) return;
    pushSceneUndo();
    sc.width = preset.width;
    sc.height = preset.height;
    sc.aspect = e.target.value;
    window.applyFrameAspect($('sceneCanvasFrame'), sCanvas, sc.width, sc.height);
    scheduleSceneSave();
    toast(`Scene-format skiftet til ${preset.label} (${sc.width}×${sc.height})`);
  });
}

// v5: Layer Visibility (inMs / outMs)
if ($('slInSec')) {
  $('slInSec').addEventListener('change', e => {
    const l = getSelectedLayer();
    if (!l) return;
    pushSceneUndo();
    l.inMs = Math.max(0, Math.round(parseFloat(e.target.value || 0) * 1000));
    renderLayerStack(); renderMultiTrack(); scheduleSceneSave();
  });
}
if ($('slOutSec')) {
  $('slOutSec').addEventListener('change', e => {
    const l = getSelectedLayer();
    if (!l) return;
    pushSceneUndo();
    const raw = e.target.value.trim();
    l.outMs = raw === '' ? null : Math.max((Number(l.inMs) || 0) + 100, Math.round(parseFloat(raw) * 1000));
    renderLayerStack(); renderMultiTrack(); scheduleSceneSave();
  });
}
if ($('btnLayerInNow')) {
  $('btnLayerInNow').addEventListener('click', () => {
    const l = getSelectedLayer();
    if (!l) return;
    pushSceneUndo();
    l.inMs = Math.round(sceneState.tMs);
    syncLayerInspector(); renderLayerStack(); renderMultiTrack(); scheduleSceneSave();
    toast(`'${l.name}' vises fra ${(l.inMs / 1000).toFixed(1)}s`);
  });
}
if ($('btnLayerOutNow')) {
  $('btnLayerOutNow').addEventListener('click', () => {
    const l = getSelectedLayer();
    if (!l) return;
    pushSceneUndo();
    l.outMs = Math.max((Number(l.inMs) || 0) + 100, Math.round(sceneState.tMs));
    syncLayerInspector(); renderLayerStack(); renderMultiTrack(); scheduleSceneSave();
    toast(`'${l.name}' skjules ved ${(l.outMs / 1000).toFixed(1)}s`);
  });
}

// v5: Add & Edit Hand-Drawn Speech Bubble / Magazine Banner Layer
if ($('btnAddBubbleLayer')) {
  $('btnAddBubbleLayer').addEventListener('click', () => {
    const sc = sceneState.scene;
    if (!sc) return;
    pushSceneUndo();
    const W = Number(sc.width || 1280);
    const H = Number(sc.height || 720);
    const dur = Number(sc.durationMs || 7000);
    const inMs = Math.round(sceneState.tMs);
    const outMs = Math.min(dur, inMs + 3000);
    const layer = {
      id: 'bub_' + Date.now(),
      name: 'Taleboble',
      type: 'bubble',
      text: 'Mig?! Man of the Year?!',
      bubbleStyle: 'speech',
      tailDir: 'bl',
      fontSize: W < H ? 40 : 32,
      maxWidth: W < H ? 520 : 420,
      bgColor: '#faf4e6',
      textColor: '#231b15',
      strokeColor: '#231b15',
      popAnim: true,
      parallax: 1.0,
      visible: true,
      opacity: 1.0,
      inMs,
      outMs,
      keyframes: [{ t: inMs, x: Math.round(W * 0.5), y: Math.round(H * 0.28), scale: 1.0, rot: 0, arc: 0, ease: 'easeOut' }],
    };
    sc.layers.push(layer);
    sceneState.selectedLayerId = layer.id;
    renderLayerStack(); renderMultiTrack(); syncLayerInspector(); updateSceneHud(); scheduleSceneSave();
    toast('Taleboble tilføjet — træk den på plads eller fastgør den til din karakter! 💬');
  });
}

function bindBubbleProp(id, key, parseFn, valId, fmt) {
  const el = $(id);
  if (!el) return;
  const ev = (el.type === 'checkbox' || el.tagName === 'SELECT') ? 'change' : 'input';
  el.addEventListener(ev, e => {
    const l = getSelectedLayer();
    if (!l || l.type !== 'bubble') return;
    pushSceneUndo(`bub_${l.id}_${key}`);
    const v = parseFn(e.target);
    l[key] = v;
    if (key === 'bubbleStyle') {
      if (v === 'banner') { l.bgColor = '#c81e1e'; l.textColor = '#ffffff'; l.tailDir = 'none'; }
      else if (v === 'shout') { l.bgColor = '#fde047'; l.textColor = '#231b15'; }
      else { l.bgColor = '#faf4e6'; l.textColor = '#231b15'; }
      syncLayerInspector();
    }
    if (valId) $(valId).textContent = fmt(v);
    scheduleSceneSave();
  });
}

bindBubbleProp('slBubbleText', 'text', el => el.value);
bindBubbleProp('slBubbleStyle', 'bubbleStyle', el => el.value);
bindBubbleProp('slBubbleTail', 'tailDir', el => el.value);
bindBubbleProp('slBubbleSize', 'fontSize', el => parseInt(el.value, 10), 'slBubbleSizeVal', v => `${v} px`);
bindBubbleProp('slBubbleWidth', 'maxWidth', el => parseInt(el.value, 10), 'slBubbleWidthVal', v => `${v} px`);
bindBubbleProp('slBubbleBg', 'bgColor', el => el.value);
bindBubbleProp('slBubbleFg', 'textColor', el => el.value);
bindBubbleProp('slBubblePop', 'popAnim', el => el.checked);

// Add Character Layer & Upload Image Layer
$('btnAddCharLayer').addEventListener('click', async () => {
  if (!sceneState.scene) return;
  const cid = $('addCharLayerSel').value;
  const charObj = (state.characters || []).find(c => c.id === cid);
  if (!charObj) return;
  pushSceneUndo();
  const sc = sceneState.scene;
  const W = Number(sc.width || 1280), H = Number(sc.height || 720);
  const aid = charObj.actions.find(a => a.id === 'step_present')?.id || charObj.actions[0]?.id || 'idle';
  const layer = {
    id: 'cl_' + Date.now(),
    name: charObj.name,
    type: 'character',
    charId: cid,
    parallax: 1.0,
    visible: true,
    opacity: 1.0,
    inMs: 0,
    outMs: null,
    flipX: false,
    glow: true,
    actionClips: [{ startMs: 0, endMs: sc.durationMs || 7000, actionId: aid, speed: 1.25, loop: true }],
    keyframes: [{ t: 0, x: Math.round(W * 0.5), y: Math.round(H * 0.85), scale: W < H ? 1.15 : 0.65, rot: 0, arc: 0, ease: 'easeInOut' }],
  };
  sc.layers.push(layer);
  sceneState.selectedLayerId = layer.id;
  await window.preloadSceneResources(sc);
  renderLayerStack(); renderMultiTrack(); syncLayerInspector(); scheduleSceneSave();
  toast(`Tilføjede ${charObj.name} til scenen ✓`);
});

const sDrop = $('sceneAssetDrop');
const sFile = $('sceneAssetInput');
sDrop.addEventListener('click', () => sFile.click());
sDrop.addEventListener('dragover', e => { e.preventDefault(); sDrop.classList.add('dragover'); });
sDrop.addEventListener('dragleave', () => sDrop.classList.remove('dragover'));
sDrop.addEventListener('drop', e => { e.preventDefault(); sDrop.classList.remove('dragover'); if (e.dataTransfer.files[0]) uploadSceneImage(e.dataTransfer.files[0]); });
sFile.addEventListener('change', e => { if (e.target.files[0]) uploadSceneImage(e.target.files[0]); sFile.value = ''; });

async function uploadSceneImage(file) {
  if (!sceneState.sceneId) return;
  toast('Behandler scene-lag...');
  const dataUrl = await fileToDataUrl(file);
  try {
    const res = await api(`/api/scenes/${sceneState.sceneId}/upload-layer`, {
      method: 'POST',
      body: JSON.stringify({
        imageDataUrl: dataUrl,
        name: file.name.replace(/\.[^.]+$/, '').slice(0, 26),
        removeBg: $('sceneUploadAlpha').checked,
      }),
    });
    sceneState.scene = res.scene;
    sceneState.selectedLayerId = res.layer.id;
    await window.preloadSceneResources(sceneState.scene);
    renderLayerStack(); renderMultiTrack(); syncLayerInspector();
    toast(`Tilføjede lag '${res.layer.name}' ✓`);
  } catch (e) {
    toast('Upload fejlede: ' + e.message);
  }
}

// v5: New Scene Modal (Pick 9:16 Reels, 4:5 Feed, 1:1, or 16:9!)
function toggleSceneModal(show) {
  if ($('sceneModal')) $('sceneModal').classList.toggle('hidden', !show);
}
$('btnNewScene').addEventListener('click', () => {
  if ($('newSceneName')) $('newSceneName').value = '';
  toggleSceneModal(true);
  $('newSceneName')?.focus();
});
$('btnCloseSceneModal')?.addEventListener('click', () => toggleSceneModal(false));
$('btnCancelScene')?.addEventListener('click', () => toggleSceneModal(false));
$('btnSaveScene')?.addEventListener('click', async () => {
  const name = ($('newSceneName')?.value || '').trim();
  if (!name) { toast('Giv scenen et navn først.'); return; }
  const aspect = $('newSceneAspect')?.value || '9:16';
  const durMs = Math.max(2000, Math.round(parseFloat($('newSceneDur')?.value || '8') * 1000));
  try {
    const res = await api('/api/scenes', {
      method: 'POST',
      body: JSON.stringify({ name, aspect, durationMs: durMs }),
    });
    sceneState.scenes = res.scenes;
    toggleSceneModal(false);
    await selectScene(res.scene.id);
    toast(`Scene '${name}' (${aspect}) oprettet ✓`);
  } catch (e) {
    toast('Fejl: ' + e.message);
  }
});

// Scene comments
$('btnSceneInlinePin').addEventListener('click', () => setScenePinMode(!sceneState.pinMode));
$('btnAddSceneComment').addEventListener('click', () => {
  const txt = $('sCommentInput').value.trim();
  if (!txt || !sceneState.scene) return;
  pushSceneUndo();
  sceneState.scene.comments = sceneState.scene.comments || [];
  sceneState.scene.comments.push({
    id: 'sc_' + Date.now(),
    timeMs: Math.round(sceneState.tMs),
    text: txt,
    pin: sceneState.pendingPin || null,
    resolved: false,
    createdAt: Math.floor(Date.now() / 1000),
  });
  sceneState.pendingPin = null;
  $('sCommentInput').value = '';
  $('sPendingPinInfo').style.display = 'none';
  renderSceneComments(); renderScenePins(); renderMultiTrack(); scheduleSceneSave();
  toast('Scene-kommentar gemt ✓');
});

// Scene Nano Banana 3 prompt pack
$('btnBuildScenePrompt').addEventListener('click', async () => {
  if (!sceneState.sceneId) return;
  try {
    const pack = await api(`/api/scenes/${sceneState.sceneId}/prompt-pack`, {
      method: 'POST',
      body: JSON.stringify({
        kind: $('sPromptKind').value,
        direction: $('sPromptDir').value,
        charId: state.charId || state.characters[0]?.id,
      }),
    });
    $('sPromptOutBox').style.display = 'flex';
    $('sPromptGuide').textContent = pack.instructionsDa;
    $('sPromptText').textContent = pack.prompt;
  } catch (e) {
    toast('Prompt-fejl: ' + e.message);
  }
});
$('btnCopyScenePrompt').addEventListener('click', async () => {
  try { await navigator.clipboard.writeText($('sPromptText').textContent); toast('Scene-prompt kopieret ✓'); } catch (_) {}
});

// Scene Exports (HTML, WebM, and 1-Click Instagram H.264 MP4!)
$('sExpHtml').addEventListener('click', () => {
  if (sceneState.sceneId) window.location.href = `/api/scenes/${sceneState.sceneId}/export/web-scene.html`;
});

async function recordSceneToWebmBlob(sc, fps) {
  const expC = document.createElement('canvas');
  expC.width = Number(sc.width || 1280);
  expC.height = Number(sc.height || 720);
  const ectx = expC.getContext('2d');
  const mime = MediaRecorder.isTypeSupported('video/webm;codecs=vp9') ? 'video/webm;codecs=vp9' : 'video/webm';
  const rec = new MediaRecorder(expC.captureStream(fps), { mimeType: mime, videoBitsPerSecond: 12_000_000 });
  const chunks = [];
  const done = new Promise(resolve => {
    rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    rec.onstop = () => resolve(new Blob(chunks, { type: mime }));
  });
  const wasPlaying = sceneState.playing;
  sceneState.playing = false;
  rec.start();
  const dur = sc.durationMs || 7000;
  const stepMs = 1000 / fps;
  for (let t = 0; t <= dur; t += stepMs) {
    window.renderSceneObject(ectx, sc, t, { useCamera: true });
    await new Promise(r => setTimeout(r, Math.max(10, Math.round(stepMs))));
  }
  rec.stop();
  const blob = await done;
  sceneState.playing = wasPlaying;
  return blob;
}

$('sExpWebm').addEventListener('click', async () => {
  const sc = sceneState.scene;
  if (!sc || typeof MediaRecorder === 'undefined') { toast('Video-optagelse ikke understøttet i denne browser.'); return; }
  const fps = parseInt($('sExpFps')?.value || '30', 10);
  const asp = (sc.aspect || window.detectAspectKey(sc.width, sc.height)).replace(':', 'x');
  toast(`Optager ${asp} scene-video (${fps} fps WebM)...`);
  const blob = await recordSceneToWebmBlob(sc, fps);
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${sc.id}_${asp}_${fps}fps.webm`;
  a.click();
  toast(`Scene-video (${fps} fps WebM) klar ✓`);
});

if ($('sExpMp4')) {
  $('sExpMp4').addEventListener('click', async () => {
    const sc = sceneState.scene;
    if (!sc || typeof MediaRecorder === 'undefined') { toast('Video-optagelse ikke understøttet i denne browser.'); return; }
    if (!state.system?.ffmpeg) {
      toast('Installér ffmpeg gratis på Mac for MP4: brew install ffmpeg (brug evt. WebM imens)');
      return;
    }
    const fps = parseInt($('sExpFps')?.value || '30', 10);
    const asp = (sc.aspect || window.detectAspectKey(sc.width, sc.height)).replace(':', 'x');
    toast(`Optager & konverterer til Instagram MP4 (${asp}, ${fps} fps)...`);
    try {
      const webmBlob = await recordSceneToWebmBlob(sc, fps);
      await window.convertWebmBlobToMp4(webmBlob, `${sc.id}_${asp}_${fps}fps.mp4`);
      toast('Instagram-klar H.264 MP4 eksporteret ✓');
    } catch (e) {
      toast('MP4-fejl: ' + e.message);
    }
  });
}

window.addEventListener('keydown', e => {
  if (!sceneState.active) return;
  if (e.key === 'Escape' && sceneState.pinMode) { setScenePinMode(false); return; }
  if (e.key === 'Escape' && sceneState.focalMode) { setFocalMode(false); return; }
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
  if (e.code === 'Space') { e.preventDefault(); $('sBtnPlay').click(); }
});

// Live Hot-Reload via Server-Sent Events (/api/events)
(function initHotReload() {
  if (typeof EventSource === 'undefined') return;
  let connectedOnce = false;

  async function checkAndApplyExternalReload() {
    if (sceneState.dragging || sceneState.saveTimer) return;
    if (sceneState.active && sceneState.sceneId) {
      try {
        const latest = await api(`/api/scenes/${sceneState.sceneId}`);
        const latestRev = typeof latest?.revision === 'number' ? latest.revision : null;
        if (latestRev !== null && latestRev === sceneState.lastSavedRevision) return;
        if (latestRev !== null && sceneState.scene && latestRev === sceneState.scene.revision) return;
        const prevT = sceneState.tMs;
        const prevLayer = sceneState.selectedLayerId;
        const prevUndo = sceneState.undoStack;
        const prevRedo = sceneState.redoStack;
        latest.width = Number(latest.width || 1280);
        latest.height = Number(latest.height || 720);
        latest.aspect = latest.aspect || window.detectAspectKey(latest.width, latest.height);
        sceneState.assetImgs.clear();
        sceneState.scene = latest;
        sceneState.tMs = Math.min(prevT, Number(latest.durationMs || 7000));
        sceneState.selectedLayerId = (latest.layers || []).some(l => l.id === prevLayer)
          ? prevLayer
          : (latest.layers?.[0]?.id || null);
        sceneState.undoStack = prevUndo;
        sceneState.redoStack = prevRedo;
        syncSceneUiFromState(latest);
        await window.preloadSceneResources(latest);
        renderLayerStack();
        renderMultiTrack();
        syncLayerInspector();
        syncCameraInspector();
        renderSceneComments();
        renderScenePins();
        updateSceneHud();
        toast('Hot-reloaded from disk ↻');
      } catch (_) {}
    } else if (typeof filmState !== 'undefined' && filmState.active && filmState.filmId) {
      try {
        const latest = await api(`/api/films/${filmState.filmId}`);
        const latestRev = typeof latest?.revision === 'number' ? latest.revision : null;
        if (latestRev !== null && latestRev === filmState.lastSavedRevision) return;
        if (latestRev !== null && filmState.film && latestRev === filmState.film.revision) return;
        sceneState.assetImgs.clear();
        await window.initOrRefreshFilmStudio();
        toast('Film hot-reloaded from disk ↻');
      } catch (_) {}
    }
  }

  try {
    const es = new EventSource('/api/events');
    es.onopen = () => {
      if (connectedOnce) checkAndApplyExternalReload();
      connectedOnce = true;
    };
    es.addEventListener('reload', () => {
      checkAndApplyExternalReload();
    });
  } catch (_) {}
})();

// Film Blueprint Modal (v9.1)
(function initBlueprintModal() {
  const modal = $('blueprintModal');
  const openBtn = $('btnBlueprintModal');
  if (!modal || !openBtn) return;

  let bpCatalog = [];
  const updateDesc = () => {
    const cur = bpCatalog.find(b => b.id === $('bpPresetSel')?.value);
    if ($('bpDesc')) $('bpDesc').textContent = cur ? cur.description : '';
  };

  openBtn.addEventListener('click', async () => {
    modal.classList.remove('hidden');
    if (bpCatalog.length === 0) {
      try {
        const res = await api('/api/blueprints');
        bpCatalog = res.blueprints || [];
        const sel = $('bpPresetSel');
        if (sel) {
          sel.innerHTML = '';
          bpCatalog.forEach(b => sel.add(new Option(b.name, b.id)));
          updateDesc();
        }
      } catch (e) {
        toast('Could not load blueprints: ' + e.message);
      }
    }
  });

  $('bpPresetSel')?.addEventListener('change', updateDesc);
  const closeFn = () => modal.classList.add('hidden');
  $('btnCloseBpModal')?.addEventListener('click', closeFn);
  $('bpBtnCancel')?.addEventListener('click', closeFn);

  $('bpBtnSubmit')?.addEventListener('click', async () => {
    const title = ($('bpTitleInput')?.value || '').trim();
    const mediaDir = ($('bpMediaDirInput')?.value || '').trim();
    const blueprint = $('bpPresetSel')?.value || 'travel_watercolor';
    const aspect = $('bpAspectSel')?.value || '9:16';
    const enableNeuralDepth = !!$('bpDepthChk')?.checked;
    if (!title || !mediaDir) {
      toast('Enter both a film title and media folder path.');
      return;
    }
    const btn = $('bpBtnSubmit');
    btn.disabled = true;
    btn.textContent = 'Building...';
    try {
      const res = await api('/api/blueprints/build', {
        method: 'POST',
        body: JSON.stringify({ title, blueprint, mediaDir, aspect, enableNeuralDepth }),
      });
      closeFn();
      const [scRes] = await Promise.all([api('/api/scenes'), loadProjectsSummary()]);
      sceneState.scenes = scRes.scenes || [];
      sceneState.projectFilter = res.filmId || '';
      if ($('sceneProjectFilter')) $('sceneProjectFilter').value = sceneState.projectFilter;
      renderSceneList();
      if (res.sceneIds?.length) await selectScene(res.sceneIds[0]);
      toast(`Blueprint film created: ${res.clipCount} scenes ✓`);
    } catch (e) {
      toast('Blueprint error: ' + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = 'Create Blueprint Film';
    }
  });
})();
