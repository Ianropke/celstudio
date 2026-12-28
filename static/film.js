/* CelStudio v5 — Samlet Film / Storyboard Sequencer (Multi-Scene Reel, Transitions, Reference Audio & Beat Markers) */

const filmState = {
  active: false,
  films: [],
  filmId: null,
  film: null,
  scenesMeta: [],
  sceneObjs: new Map(), // sceneId -> full scene JSON
  bridgeVideos: new Map(), // transitionVideo -> HTMLVideoElement
  selectedClipIdx: 0,
  playing: false,
  tMs: 0,
  lastTs: 0,
  saveTimer: null,
  showEasterEggs: true,
  showSafeZones: false,
  undoStack: [],
  redoStack: [],
  lastUndoKey: null,
  lastUndoTs: 0,
};

const fCanvas = $('filmCanvas');
const fCtx = fCanvas ? fCanvas.getContext('2d') : null;
const fBufA = document.createElement('canvas');
const fCtxA = fBufA.getContext('2d');
const fBufB = document.createElement('canvas');
const fCtxB = fBufB.getContext('2d');

const TRANS_LABELS = {
  cut: '✂ Cut',
  'video-bridge': '🎬 Bridge',
  'whip-pan': '💨 Whip-Pan',
  'object-drop-cut': '🍳 Drop-Cut',
  'smoke-wipe': '☁ Smoke-Wipe',
  'snap-zoom': '🔎 Snap-Zoom',
  'beat-flash': '⚡ Beat-Flash',
  fade: '🌫 Fade',
  fadeBlack: '🌑 Black',
  wipeLeft: '➡ Wipe',
  iris: '◎ Iris',
};

function captureFilmSnapshot() {
  if (!filmState.film) return null;
  return JSON.stringify({
    name: filmState.film.name,
    width: filmState.film.width,
    height: filmState.film.height,
    aspect: filmState.film.aspect,
    fps: filmState.film.fps,
    audio: filmState.film.audio,
    beats: filmState.film.beats,
    clips: filmState.film.clips,
    selectedClipIdx: filmState.selectedClipIdx,
  });
}

function pushFilmUndo(coalesceKey = null) {
  const snap = captureFilmSnapshot();
  if (!snap) return;
  const now = Date.now();
  if (coalesceKey && filmState.lastUndoKey === coalesceKey && (now - filmState.lastUndoTs) < 550 && filmState.undoStack.length > 0) {
    filmState.lastUndoTs = now;
    return;
  }
  filmState.lastUndoKey = coalesceKey;
  filmState.lastUndoTs = now;
  filmState.undoStack.push(snap);
  if (filmState.undoStack.length > 35) filmState.undoStack.shift();
  filmState.redoStack.length = 0;
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
}

async function restoreFilmSnapshot(snapStr) {
  const snap = JSON.parse(snapStr);
  Object.assign(filmState.film, {
    name: snap.name,
    width: snap.width,
    height: snap.height,
    aspect: snap.aspect,
    fps: snap.fps,
    audio: snap.audio,
    beats: snap.beats,
    clips: snap.clips,
  });
  filmState.selectedClipIdx = Math.max(0, Math.min((snap.clips || []).length - 1, snap.selectedClipIdx || 0));
  applyFilmUIFromState();
  await ensureFilmScenesLoaded(filmState.film);
  renderFilmStoryboard();
  renderBeatRuler();
  syncClipInspector();
  scheduleFilmSave();
}

window.undoFilm = function undoFilm() {
  if (!filmState.undoStack.length || !filmState.film) return;
  const cur = captureFilmSnapshot();
  if (cur) filmState.redoStack.push(cur);
  const prev = filmState.undoStack.pop();
  filmState.lastUndoKey = null;
  restoreFilmSnapshot(prev);
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
  toast('Film fortrudt (Cmd+Z)');
};

window.redoFilm = function redoFilm() {
  if (!filmState.redoStack.length || !filmState.film) return;
  const cur = captureFilmSnapshot();
  if (cur) filmState.undoStack.push(cur);
  const next = filmState.redoStack.pop();
  filmState.lastUndoKey = null;
  restoreFilmSnapshot(next);
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();
  toast('Film gendannet (Cmd+Shift+Z)');
};

window.pauseFilmPlayback = function pauseFilmPlayback() {
  filmState.playing = false;
  if ($('fBtnPlay')) $('fBtnPlay').textContent = 'Afspil';
  const aEl = $('filmAudioEl');
  if (aEl && !aEl.paused) aEl.pause();
};

function getFilmTotalMs(film = filmState.film) {
  if (!film || !film.clips || !film.clips.length) return 0;
  return film.clips.reduce((s, c) => s + Math.max(200, Number(c.durationMs) || 5000), 0);
}

function scheduleFilmSave() {
  if (!filmState.filmId || !filmState.film) return;
  setSaveStatus('saving');
  clearTimeout(filmState.saveTimer);
  filmState.saveTimer = setTimeout(async () => {
    try {
      const payload = {
        name: filmState.film.name,
        width: filmState.film.width,
        height: filmState.film.height,
        aspect: filmState.film.aspect,
        fps: filmState.film.fps,
        audio: filmState.film.audio,
        beats: filmState.film.beats,
        clips: filmState.film.clips,
      };
      if (typeof filmState.film.revision === 'number') {
        payload.baseRevision = filmState.film.revision;
      }
      const res = await api(`/api/films/${filmState.filmId}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      if (res?.film && typeof res.film.revision === 'number') {
        filmState.film.revision = res.film.revision;
        filmState.lastSavedRevision = res.film.revision;
      }
      setSaveStatus('saved');
      const r = await api('/api/films');
      filmState.films = r.films || [];
      renderFilmList();
    } catch (e) {
      if (String(e.message || '').includes('revision conflict')) {
        toast('Filmen blev ændret eksternt (konflikt) — genindlæs for at hente nyeste version.');
      } else {
        toast('Kunne ikke gemme film: ' + e.message);
      }
    } finally {
      filmState.saveTimer = null;
    }
  }, 350);
}

async function ensureFilmScenesLoaded(film) {
  if (!film) return;
  const needed = new Set((film.clips || []).map(c => c.sceneId).filter(Boolean));
  const jobs = [];
  for (const sid of needed) {
    jobs.push((async () => {
      try {
        const sc = await api(`/api/scenes/${sid}`);
        filmState.sceneObjs.set(sid, sc);
        if (typeof window.preloadSceneResources === 'function') {
          await window.preloadSceneResources(sc);
        }
      } catch (_) {}
    })());
  }
  for (const c of (film.clips || [])) {
    if (c.transition === 'video-bridge' && c.transitionVideo && !filmState.bridgeVideos.has(c.transitionVideo)) {
      const vid = document.createElement('video');
      vid.muted = true;
      vid.playsInline = true;
      vid.preload = 'auto';
      vid.src = c.transitionVideo.startsWith('library/')
        ? `/api/${c.transitionVideo}`
        : `/api/scenes/${c.sceneId}/assets/${encodeURIComponent(c.transitionVideo)}`;
      filmState.bridgeVideos.set(c.transitionVideo, vid);
    }
  }
  await Promise.all(jobs);
}

window.initOrRefreshFilmStudio = async function initOrRefreshFilmStudio() {
  try {
    sceneState.actionData.clear();
    const [fRes, sRes] = await Promise.all([api('/api/films'), api('/api/scenes')]);
    filmState.films = fRes.films || [];
    filmState.scenesMeta = sRes.scenes || [];
    renderFilmList();
    renderScenePool();
    if (!filmState.filmId && filmState.films.length > 0) {
      await selectFilm(filmState.films[0].id);
    } else if (filmState.film) {
      $('actionNameInput').value = filmState.film.name || '';
      await ensureFilmScenesLoaded(filmState.film);
      renderFilmStoryboard();
      renderBeatRuler();
      syncClipInspector();
    }
  } catch (e) {
    toast('Kunne ikke indlæse Samlet film: ' + e.message);
  }
};

function syncAudioElementFromFilm() {
  const f = filmState.film;
  const aEl = $('filmAudioEl');
  const chip = $('fAudioStatusChip');
  const dropLbl = $('filmAudioDropLabel');
  if (!f || !aEl) return;
  const aud = f.audio || {};
  if (aud.file) {
    const src = `/api/films/${f.id}/audio/${encodeURIComponent(aud.file)}`;
    if (aEl.dataset.src !== src) {
      aEl.src = src;
      aEl.dataset.src = src;
      aEl.load();
    }
    aEl.volume = Math.max(0, Math.min(1, Number(aud.volume ?? 0.85)));
    if (chip) { chip.textContent = `🎵 ${aud.name || aud.file}`; chip.className = 'badge badge-ok'; }
    if (dropLbl) dropLbl.textContent = `🎵 ${aud.name || aud.file} (klik for at skifte)`;
  } else {
    aEl.removeAttribute('src');
    aEl.dataset.src = '';
    if (chip) { chip.textContent = 'Ingen reference-musik'; chip.className = 'badge'; }
    if (dropLbl) dropLbl.textContent = '+ Træk .mp3 / .m4a / .wav lydspor ind';
  }
  if ($('fAudioOffset')) $('fAudioOffset').value = ((Number(aud.offsetMs) || 0) / 1000).toFixed(1);
  if ($('fAudioVol')) $('fAudioVol').value = aud.volume ?? 0.85;
  if ($('fAudioVolVal')) $('fAudioVolVal').textContent = `${Math.round((aud.volume ?? 0.85) * 100)}%`;
  if ($('fAudioMuteExport')) $('fAudioMuteExport').checked = aud.muteOnExport !== false;
}

function applyFilmUIFromState() {
  const f = filmState.film;
  if (!f) return;
  const W = Number(f.width || 1080);
  const H = Number(f.height || 1920);
  const asp = f.aspect || window.detectAspectKey(W, H);
  f.width = W; f.height = H; f.aspect = asp;
  window.applyFrameAspect($('filmCanvasFrame'), fCanvas, W, H);
  if (fBufA.width !== W || fBufA.height !== H) { fBufA.width = W; fBufA.height = H; }
  if (fBufB.width !== W || fBufB.height !== H) { fBufB.width = W; fBufB.height = H; }
  if ($('fFormatSelect')) $('fFormatSelect').value = asp;
  if ($('fExportAspectBadge')) {
    const p = window.CEL_ASPECT_PRESETS[asp];
    $('fExportAspectBadge').textContent = p ? p.label : asp;
  }
  if (filmState.active) $('actionNameInput').value = f.name || '';
  const total = Math.max(100, getFilmTotalMs(f));
  if ($('fScrubSlider')) $('fScrubSlider').max = total;
  if ($('fTotalLabel')) $('fTotalLabel').textContent = `Total: ${(total / 1000).toFixed(1)}s`;
  syncAudioElementFromFilm();
}

async function selectFilm(filmId) {
  window.pauseFilmPlayback();
  filmState.filmId = filmId;
  const f = await api(`/api/films/${filmId}`);
  filmState.film = f;
  filmState.tMs = 0;
  filmState.selectedClipIdx = 0;
  filmState.undoStack = [];
  filmState.redoStack = [];
  filmState.lastUndoKey = null;
  if (typeof window.syncUndoButtons === 'function') window.syncUndoButtons();

  applyFilmUIFromState();
  await ensureFilmScenesLoaded(f);
  renderFilmList();
  renderFilmStoryboard();
  renderBeatRuler();
  syncClipInspector();
  updateFilmHud();
}

/* === Left Sidebar: Films & Scene Pool === */
function renderFilmList() {
  const list = $('filmList');
  if (!list) return;
  list.innerHTML = '';
  filmState.films.forEach(f => {
    const btn = document.createElement('button');
    btn.className = 'list-item' + (f.id === filmState.filmId ? ' active' : '');
    btn.innerHTML = `
      <div style="min-width:0;">
        <div class="list-item-title">${escapeHtml(f.name)}</div>
        <div class="list-item-meta">${escapeHtml(f.aspect || '9:16')} · ${Number(f.clipCount) || 0} klip · ${(f.totalDurationMs / 1000).toFixed(1)}s</div>
      </div>
      ${f.hasAudio ? '<span class="badge badge-ok">🎵</span>' : ''}
    `;
    btn.addEventListener('click', () => selectFilm(f.id));
    list.appendChild(btn);
  });
}

function renderScenePool() {
  const pool = $('filmScenePool');
  if (!pool) return;
  pool.innerHTML = '';
  filmState.scenesMeta.forEach(s => {
    const row = document.createElement('div');
    row.className = 'layer-row';
    const asp = s.aspect || window.detectAspectKey(s.width, s.height);
    row.innerHTML = `
      <div style="min-width:0;">
        <div class="list-item-title" style="font-size:12px;">${escapeHtml(s.name)}</div>
        <div class="list-item-meta">${escapeHtml(asp)} · ${(s.durationMs / 1000).toFixed(1)}s</div>
      </div>
      <button class="btn btn-xs">+ Tilføj</button>
    `;
    row.querySelector('button').addEventListener('click', async e => {
      e.stopPropagation();
      if (!filmState.film) return;
      pushFilmUndo();
      const isFirst = (filmState.film.clips || []).length === 0;
      filmState.film.clips = filmState.film.clips || [];
      filmState.film.clips.push({
        id: 'clip_' + Date.now(),
        sceneId: s.id,
        durationMs: Number(s.durationMs || 7000),
        transition: isFirst ? 'cut' : 'fade',
        transitionMs: 450,
      });
      filmState.selectedClipIdx = filmState.film.clips.length - 1;
      await ensureFilmScenesLoaded(filmState.film);
      applyFilmUIFromState();
      renderFilmStoryboard();
      renderBeatRuler();
      syncClipInspector();
      scheduleFilmSave();
      toast(`Tilføjede '${s.name}' til filmen ✓`);
    });
    pool.appendChild(row);
  });
}

/* === Storyboard Timeline & Beat Marker Ruler === */
function getClipStartMs(idx) {
  const clips = filmState.film?.clips || [];
  let acc = 0;
  for (let i = 0; i < idx && i < clips.length; i++) {
    acc += Math.max(200, Number(clips[i].durationMs) || 5000);
  }
  return acc;
}

function renderBeatRuler() {
  const bar = $('filmBeatBar');
  if (!bar || !filmState.film) return;
  bar.innerHTML = '';
  const total = Math.max(100, getFilmTotalMs(filmState.film));
  (filmState.film.beats || []).forEach((bMs, idx) => {
    const dot = document.createElement('div');
    dot.className = 'beat-dot';
    dot.style.left = `${Math.min(100, (bMs / total) * 100)}%`;
    dot.title = `Beat #${idx + 1} @ ${(bMs / 1000).toFixed(2)}s (klik for at spole · Shift+klik for at slette)`;
    dot.addEventListener('click', e => {
      e.stopPropagation();
      if (e.shiftKey) {
        pushFilmUndo();
        filmState.film.beats.splice(idx, 1);
        renderBeatRuler();
        scheduleFilmSave();
      } else {
        seekFilm(bMs);
      }
    });
    bar.appendChild(dot);
  });
  const ph = document.createElement('div');
  ph.className = 'beat-playhead';
  ph.id = 'filmBeatPlayhead';
  ph.style.left = `${Math.min(100, (filmState.tMs / total) * 100)}%`;
  bar.appendChild(ph);
}

function renderFilmStoryboard() {
  const wrap = $('filmStoryboard');
  if (!wrap || !filmState.film) return;
  wrap.innerHTML = '';
  const clips = filmState.film.clips || [];
  const total = Math.max(100, getFilmTotalMs(filmState.film));
  if ($('fTotalLabel')) $('fTotalLabel').textContent = `Total: ${(total / 1000).toFixed(1)}s`;
  if ($('fScrubSlider')) $('fScrubSlider').max = total;

  if (!clips.length) {
    wrap.innerHTML = `<div class="muted" style="padding:14px;">Ingen klip i filmen endnu — klik <strong>+ Tilføj</strong> ud for en scene i venstre kolonne!</div>`;
    return;
  }

  clips.forEach((cl, idx) => {
    if (idx > 0) {
      const chip = document.createElement('span');
      chip.className = 'sb-trans-chip';
      const tl = TRANS_LABELS[cl.transition || 'cut'] || cl.transition;
      chip.textContent = cl.transition && cl.transition !== 'cut' ? `${tl} ${cl.transitionMs || 450}ms` : tl;
      wrap.appendChild(chip);
    }
    const scMeta = filmState.scenesMeta.find(s => s.id === cl.sceneId) || filmState.sceneObjs.get(cl.sceneId);
    const card = document.createElement('div');
    card.className = 'sb-clip' + (idx === filmState.selectedClipIdx ? ' active' : '');
    const dur = Math.max(200, Number(cl.durationMs) || 5000);
    const lockTag = scMeta?.locked ? ' 🔒' : '';
    const takeTag = scMeta?.activeTake ? ` · Take ${escapeHtml(scMeta.activeTake)}` : '';
    card.style.flexGrow = String(Math.max(1, Math.round(dur / 1000)));
    card.innerHTML = `
      <div class="sb-clip-title">${idx + 1}. ${escapeHtml(scMeta?.name || cl.sceneId)}${lockTag}</div>
      <div class="sb-clip-meta">
        <span>${(dur / 1000).toFixed(1)}s${takeTag}</span>
        <span>${escapeHtml(scMeta?.aspect || '')}</span>
      </div>
    `;
    card.addEventListener('click', () => {
      filmState.selectedClipIdx = idx;
      seekFilm(getClipStartMs(idx));
      renderFilmStoryboard();
      syncClipInspector();
    });
    wrap.appendChild(card);
  });
}

function syncClipInspector() {
  const clips = filmState.film?.clips || [];
  const cl = clips[filmState.selectedClipIdx];
  if (!cl) {
    if ($('fClipSceneTitle')) $('fClipSceneTitle').textContent = 'Intet klip valgt';
    return;
  }
  const scMeta = filmState.scenesMeta.find(s => s.id === cl.sceneId) || filmState.sceneObjs.get(cl.sceneId);
  $('fClipSceneTitle').textContent = `Klip ${filmState.selectedClipIdx + 1}: ${scMeta?.name || cl.sceneId}`;
  $('fClipDur').value = ((Number(cl.durationMs) || 5000) / 1000).toFixed(1);
  $('fClipTrans').value = cl.transition || 'cut';
  $('fClipTransMs').value = Number(cl.transitionMs ?? 450);
  $('fClipTrans').disabled = filmState.selectedClipIdx === 0;
  $('fClipTransMs').disabled = filmState.selectedClipIdx === 0 || (cl.transition || 'cut') === 'cut';
}

/* === Multi-Scene Compositor & Real-Time Transitions === */
function locateFilmTime(tMs, film = filmState.film) {
  const clips = film?.clips || [];
  if (!clips.length) return null;
  let acc = 0;
  for (let i = 0; i < clips.length; i++) {
    const dur = Math.max(200, Number(clips[i].durationMs) || 5000);
    if (tMs < acc + dur || i === clips.length - 1) {
      return { idx: i, clip: clips[i], localMs: Math.max(0, Math.min(dur, tMs - acc)), clipStartMs: acc, clipDur: dur };
    }
    acc += dur;
  }
  return null;
}

function renderFilmFrame(ctx, tMs, film = filmState.film) {
  if (!film || !ctx) return;
  const W = Number(film.width || 1080);
  const H = Number(film.height || 1920);
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = '#0d1522';
  ctx.fillRect(0, 0, W, H);

  const loc = locateFilmTime(tMs, film);
  if (!loc) return;
  const curSc = filmState.sceneObjs.get(loc.clip.sceneId);
  if (!curSc) return;

  const trans = loc.idx > 0 ? (loc.clip.transition || 'cut') : 'cut';
  const maxTrans = loc.clipDur * (trans === 'video-bridge' ? 0.75 : 0.6);
  const transMs = trans === 'cut' ? 0 : Math.min(maxTrans, Number(loc.clip.transitionMs) || (trans === 'video-bridge' ? 1200 : 450));

  if (trans === 'video-bridge' && transMs > 0 && loc.clip.transitionVideo) {
    const bvid = filmState.bridgeVideos.get(loc.clip.transitionVideo);
    if (loc.localMs < transMs) {
      if (bvid && bvid.readyState >= 2 && Number.isFinite(bvid.duration) && bvid.duration > 0) {
        const u = Math.max(0, Math.min(1, loc.localMs / transMs));
        const targetSec = Math.min(bvid.duration - 0.02, u * bvid.duration);
        if (Math.abs((bvid.currentTime || 0) - targetSec) > 0.04) {
          try { bvid.currentTime = targetSec; } catch (_) {}
        }
        ctx.drawImage(bvid, 0, 0, W, H);
      } else {
        const prevClip = film.clips[loc.idx - 1];
        const prevSc = prevClip ? filmState.sceneObjs.get(prevClip.sceneId) : null;
        if (fBufA.width !== W || fBufA.height !== H) { fBufA.width = W; fBufA.height = H; }
        if (fBufB.width !== W || fBufB.height !== H) { fBufB.width = W; fBufB.height = H; }
        if (prevSc) window.renderSceneObject(fCtxA, prevSc, Number(prevSc.durationMs || 5000), { targetW: W, targetH: H, useCamera: true, showEasterEggs: filmState.showEasterEggs });
        window.renderSceneObject(fCtxB, curSc, 0, { targetW: W, targetH: H, useCamera: true, showEasterEggs: filmState.showEasterEggs });
        const u = Math.max(0, Math.min(1, loc.localMs / transMs));
        ctx.drawImage(fBufA, 0, 0);
        ctx.save(); ctx.globalAlpha = u; ctx.drawImage(fBufB, 0, 0); ctx.restore();
      }
    } else {
      const scDur = Number(curSc.durationMs || loc.clipDur);
      const sampleT = scDur > 0 ? Math.min(scDur, Math.max(0, loc.localMs - transMs)) : Math.max(0, loc.localMs - transMs);
      window.renderSceneObject(ctx, curSc, sampleT, { targetW: W, targetH: H, useCamera: true, showEasterEggs: filmState.showEasterEggs });
    }
  } else if (trans !== 'cut' && transMs > 0 && loc.localMs < transMs) {
    const prevClip = film.clips[loc.idx - 1];
    const prevSc = filmState.sceneObjs.get(prevClip.sceneId);
    const u = Math.max(0, Math.min(1, loc.localMs / transMs));
    const easeU = u < 0.5 ? 2 * u * u : 1 - Math.pow(-2 * u + 2, 2) / 2;

    if (fBufA.width !== W || fBufA.height !== H) { fBufA.width = W; fBufA.height = H; }
    if (fBufB.width !== W || fBufB.height !== H) { fBufB.width = W; fBufB.height = H; }

    if (prevSc) {
      const prevDur = Number(prevClip.durationMs || prevSc.durationMs || 5000);
      window.renderSceneObject(fCtxA, prevSc, Math.min(prevSc.durationMs || prevDur, prevDur), { targetW: W, targetH: H, useCamera: true, showEasterEggs: filmState.showEasterEggs });
    }
    window.renderSceneObject(fCtxB, curSc, loc.localMs, { targetW: W, targetH: H, useCamera: true, showEasterEggs: filmState.showEasterEggs });

    if (trans === 'whip-pan') {
      const dx = Math.round(W * easeU);
      ctx.drawImage(fBufA, -dx, 0);
      ctx.drawImage(fBufB, W - dx, 0);
    } else if (trans === 'object-drop-cut') {
      ctx.drawImage(fBufA, 0, 0);
      if (u < 0.72) {
        const dropU = Math.pow(u / 0.72, 2);
        const yOff = Math.round(-H + H * dropU);
        ctx.drawImage(fBufB, 0, yOff);
        ctx.fillStyle = '#141418';
        ctx.fillRect(0, yOff + H - 8, W, 12);
      } else {
        const impU = (u - 0.72) / 0.28;
        const shakeY = Math.round(Math.sin(impU * Math.PI * 3) * 20 * (1 - impU));
        ctx.drawImage(fBufB, 0, shakeY);
      }
    } else if (trans === 'smoke-wipe') {
      ctx.drawImage(fBufA, 0, 0);
      ctx.save();
      ctx.beginPath();
      const sweepY = H * (1.15 - easeU * 1.45);
      for (let i = 0; i <= 8; i++) {
        const cx = (i / 8) * W;
        const rad = (0.28 + 0.16 * Math.sin(i * 1.7 + u * 5)) * W * (0.4 + easeU * 1.35);
        const cy = sweepY + Math.sin(i * 2.1) * H * 0.09;
        ctx.moveTo(cx + rad, cy);
        ctx.arc(cx, cy, rad, 0, Math.PI * 2);
      }
      if (easeU > 0.85) ctx.rect(0, 0, W, H);
      ctx.clip();
      ctx.drawImage(fBufB, 0, 0);
      ctx.restore();
    } else if (trans === 'snap-zoom') {
      ctx.save();
      if (u < 0.5) {
        const z = 1 + (u * 2) * 0.55;
        ctx.translate(W / 2, H / 2); ctx.scale(z, z); ctx.translate(-W / 2, -H / 2);
        ctx.drawImage(fBufA, 0, 0);
      } else {
        const z = 1.25 - ((u - 0.5) * 2) * 0.25;
        ctx.translate(W / 2, H / 2); ctx.scale(z, z); ctx.translate(-W / 2, -H / 2);
        ctx.drawImage(fBufB, 0, 0);
      }
      ctx.restore();
    } else if (trans === 'beat-flash') {
      ctx.drawImage(u < 0.35 ? fBufA : fBufB, 0, 0);
      const flashA = u < 0.35 ? (u / 0.35) : (1 - (u - 0.35) / 0.65);
      ctx.fillStyle = `rgba(255, 216, 77, ${Math.max(0, Math.min(1, flashA)).toFixed(3)})`;
      ctx.fillRect(0, 0, W, H);
    } else if (trans === 'fade') {
      ctx.drawImage(fBufA, 0, 0);
      ctx.save();
      ctx.globalAlpha = easeU;
      ctx.drawImage(fBufB, 0, 0);
      ctx.restore();
    } else if (trans === 'fadeBlack') {
      ctx.fillStyle = '#000';
      ctx.fillRect(0, 0, W, H);
      ctx.save();
      if (easeU < 0.5) {
        ctx.globalAlpha = 1 - easeU * 2;
        ctx.drawImage(fBufA, 0, 0);
      } else {
        ctx.globalAlpha = (easeU - 0.5) * 2;
        ctx.drawImage(fBufB, 0, 0);
      }
      ctx.restore();
    } else if (trans === 'wipeLeft') {
      const splitX = Math.round(W * (1 - easeU));
      ctx.drawImage(fBufA, 0, 0);
      ctx.save();
      ctx.beginPath();
      ctx.rect(splitX, 0, W - splitX, H);
      ctx.clip();
      ctx.drawImage(fBufB, 0, 0);
      ctx.restore();
      ctx.strokeStyle = '#141418';
      ctx.lineWidth = 6;
      ctx.beginPath();
      ctx.moveTo(splitX, 0);
      ctx.lineTo(splitX, H);
      ctx.stroke();
    } else if (trans === 'iris') {
      const maxR = Math.hypot(W / 2, H / 2) * 1.05;
      ctx.drawImage(fBufA, 0, 0);
      ctx.save();
      ctx.beginPath();
      ctx.arc(W / 2, H / 2, maxR * easeU, 0, Math.PI * 2);
      ctx.clip();
      ctx.drawImage(fBufB, 0, 0);
      ctx.restore();
      ctx.strokeStyle = '#141418';
      ctx.lineWidth = 6;
      ctx.beginPath();
      ctx.arc(W / 2, H / 2, maxR * easeU, 0, Math.PI * 2);
      ctx.stroke();
    }
  } else {
    const scDur = Number(curSc.durationMs || loc.clipDur);
    const sampleT = scDur > 0 ? Math.min(scDur, loc.localMs % Math.max(1, scDur + 1)) : loc.localMs;
    window.renderSceneObject(ctx, curSc, sampleT, { targetW: W, targetH: H, useCamera: true, showEasterEggs: filmState.showEasterEggs });
  }
  if (filmState.showSafeZones && typeof window.drawIgSafeZones === 'function') {
    const eff = window.resolveSceneTake ? window.resolveSceneTake(curSc) : curSc;
    window.drawIgSafeZones(ctx, W, H, eff.layers || [], loc.localMs);
  }
}

function updateFilmHud() {
  const f = filmState.film;
  if (!f) return;
  const total = getFilmTotalMs(f);
  const loc = locateFilmTime(filmState.tMs, f);
  const scMeta = loc ? (filmState.scenesMeta.find(s => s.id === loc.clip.sceneId) || filmState.sceneObjs.get(loc.clip.sceneId)) : null;
  if ($('fHudClip')) $('fHudClip').textContent = loc ? `Klip ${loc.idx + 1}/${f.clips.length} · ${scMeta?.name || loc.clip.sceneId}` : 'Ingen klip';
  if ($('fHudTime')) $('fHudTime').textContent = `${(filmState.tMs / 1000).toFixed(2)}s / ${(total / 1000).toFixed(2)}s`;
  const ph = $('filmBeatPlayhead');
  if (ph && total > 0) ph.style.left = `${Math.min(100, (filmState.tMs / total) * 100)}%`;
}

function seekFilm(ms) {
  const total = Math.max(100, getFilmTotalMs(filmState.film));
  filmState.tMs = Math.max(0, Math.min(total, ms));
  if ($('fScrubSlider')) $('fScrubSlider').value = Math.round(filmState.tMs);
  const aEl = $('filmAudioEl');
  if (aEl && aEl.dataset.src) {
    const off = Number(filmState.film?.audio?.offsetMs || 0);
    try { aEl.currentTime = Math.max(0, (off + filmState.tMs) / 1000); } catch (_) {}
  }
  updateFilmHud();
}

function toggleFilmPlay() {
  if (!filmState.film || !filmState.film.clips?.length) return;
  filmState.playing = !filmState.playing;
  if ($('fBtnPlay')) $('fBtnPlay').textContent = filmState.playing ? 'Pause' : 'Afspil';
  const aEl = $('filmAudioEl');
  if (aEl && aEl.dataset.src) {
    const off = Number(filmState.film?.audio?.offsetMs || 0);
    if (filmState.playing) {
      try { aEl.currentTime = Math.max(0, (off + filmState.tMs) / 1000); aEl.play().catch(() => {}); } catch (_) {}
    } else {
      aEl.pause();
    }
  }
}

function filmLoop(ts) {
  if (!filmState.lastTs) filmState.lastTs = ts;
  const dt = Math.min(ts - filmState.lastTs, 64);
  filmState.lastTs = ts;

  if (filmState.active && filmState.film && fCtx) {
    const total = getFilmTotalMs(filmState.film);
    if (filmState.playing && total > 0) {
      const prevT = filmState.tMs;
      filmState.tMs = (filmState.tMs + dt) % total;
      // Re-sync reference music on loop wrap & enforce hard audioCutMs silence
      const aEl = $('filmAudioEl');
      if (aEl && aEl.dataset.src) {
        const cutMs = filmState.film?.audio?.audioCutMs;
        if (cutMs && filmState.tMs >= Number(cutMs)) {
          if (!aEl.paused) aEl.pause();
        } else if (filmState.tMs < prevT || (aEl.paused && (!cutMs || filmState.tMs < Number(cutMs)))) {
          const off = Number(filmState.film?.audio?.offsetMs || 0);
          try { aEl.currentTime = Math.max(0, (off + filmState.tMs) / 1000); aEl.play().catch(() => {}); } catch (_) {}
        }
      }
      if ($('fScrubSlider')) $('fScrubSlider').value = Math.round(filmState.tMs);
      updateFilmHud();
    }
    renderFilmFrame(fCtx, filmState.tMs, filmState.film);
  }
  requestAnimationFrame(filmLoop);
}
requestAnimationFrame(filmLoop);

/* === Event Wiring for Samlet film === */
$('actionNameInput')?.addEventListener('input', e => {
  if (filmState.active && filmState.film) {
    pushFilmUndo('film_name');
    filmState.film.name = e.target.value;
    scheduleFilmSave();
  }
});

$('fBtnPlay')?.addEventListener('click', toggleFilmPlay);
$('fBtnStart')?.addEventListener('click', () => seekFilm(0));
$('fBtnPrevClip')?.addEventListener('click', () => {
  if (!filmState.film?.clips?.length) return;
  filmState.selectedClipIdx = Math.max(0, filmState.selectedClipIdx - 1);
  seekFilm(getClipStartMs(filmState.selectedClipIdx));
  renderFilmStoryboard(); syncClipInspector();
});
$('fBtnNextClip')?.addEventListener('click', () => {
  const n = filmState.film?.clips?.length || 0;
  if (!n) return;
  filmState.selectedClipIdx = Math.min(n - 1, filmState.selectedClipIdx + 1);
  seekFilm(getClipStartMs(filmState.selectedClipIdx));
  renderFilmStoryboard(); syncClipInspector();
});
$('fScrubSlider')?.addEventListener('input', e => {
  window.pauseFilmPlayback();
  seekFilm(Number(e.target.value));
});
$('filmBeatBar')?.addEventListener('click', e => {
  const r = $('filmBeatBar').getBoundingClientRect();
  const frac = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
  seekFilm(frac * Math.max(100, getFilmTotalMs(filmState.film)));
});

function addBeatAtPlayhead() {
  if (!filmState.film) return;
  pushFilmUndo();
  filmState.film.beats = filmState.film.beats || [];
  filmState.film.beats.push(Math.round(filmState.tMs));
  filmState.film.beats.sort((a, b) => a - b);
  renderBeatRuler();
  scheduleFilmSave();
  toast(`♪ Beat markeret ved ${(filmState.tMs / 1000).toFixed(2)}s`);
}
$('fBtnMarkBeat')?.addEventListener('click', addBeatAtPlayhead);
$('fBtnClearBeats')?.addEventListener('click', () => {
  if (!filmState.film || !filmState.film.beats?.length) return;
  pushFilmUndo();
  filmState.film.beats = [];
  renderBeatRuler();
  scheduleFilmSave();
  toast('Beat markers cleared');
});

$('fOptEasterEggs')?.addEventListener('change', e => { filmState.showEasterEggs = e.target.checked; });
$('fOptSafeZones')?.addEventListener('change', e => { filmState.showSafeZones = e.target.checked; });

$('fBtnAnalyzeBeats')?.addEventListener('click', async () => {
  if (!filmState.filmId) return;
  toast('Analyzing reference audio beats...');
  try {
    const offMs = Math.round(parseFloat($('fAudioOffset')?.value || '0') * 1000);
    const res = await api(`/api/films/${filmState.filmId}/analyze-beats`, {
      method: 'POST',
      body: JSON.stringify({ targetBpm: filmState.film?.bpm || 112, offsetMs: offMs }),
    });
    filmState.film = res.film;
    renderBeatRuler();
    toast(`Detected ${res.analysis.beats.length} beats @ ${res.analysis.bpm} BPM ✓`);
  } catch (e) {
    toast('Beat analysis failed: ' + e.message);
  }
});

$('fFormatSelect')?.addEventListener('change', e => {
  if (!filmState.film) return;
  const preset = window.CEL_ASPECT_PRESETS[e.target.value];
  if (!preset) return;
  pushFilmUndo();
  filmState.film.width = preset.width;
  filmState.film.height = preset.height;
  filmState.film.aspect = e.target.value;
  applyFilmUIFromState();
  scheduleFilmSave();
  toast(`Film-format skiftet til ${preset.label}`);
});

$('btnNewFilm')?.addEventListener('click', async () => {
  const name = prompt('Navn på ny samlet film (fx: Man of the Year — 30 sek. Reel):');
  if (!name || !name.trim()) return;
  try {
    const res = await api('/api/films', {
      method: 'POST',
      body: JSON.stringify({ name: name.trim(), aspect: '9:16', fps: 30, clips: [] }),
    });
    filmState.films = res.films;
    await selectFilm(res.film.id);
    toast(`Film '${name.trim()}' (9:16 Reels) oprettet ✓`);
  } catch (e) {
    toast('Kunne ikke oprette film: ' + e.message);
  }
});

// Selected Clip Controls
$('fClipDur')?.addEventListener('change', e => {
  const cl = filmState.film?.clips?.[filmState.selectedClipIdx];
  if (!cl) return;
  pushFilmUndo();
  cl.durationMs = Math.max(500, Math.round(parseFloat(e.target.value || 5) * 1000));
  applyFilmUIFromState(); renderFilmStoryboard(); renderBeatRuler(); scheduleFilmSave();
});
$('fClipTrans')?.addEventListener('change', e => {
  const cl = filmState.film?.clips?.[filmState.selectedClipIdx];
  if (!cl) return;
  pushFilmUndo();
  cl.transition = e.target.value;
  syncClipInspector(); renderFilmStoryboard(); scheduleFilmSave();
});
$('fClipTransMs')?.addEventListener('change', e => {
  const cl = filmState.film?.clips?.[filmState.selectedClipIdx];
  if (!cl) return;
  pushFilmUndo();
  cl.transitionMs = Math.max(0, Math.min(2000, parseInt(e.target.value || 450, 10)));
  renderFilmStoryboard(); scheduleFilmSave();
});
$('fClipLeft')?.addEventListener('click', () => {
  const clips = filmState.film?.clips;
  const i = filmState.selectedClipIdx;
  if (!clips || i <= 0) return;
  pushFilmUndo();
  [clips[i - 1], clips[i]] = [clips[i], clips[i - 1]];
  filmState.selectedClipIdx = i - 1;
  renderFilmStoryboard(); syncClipInspector(); scheduleFilmSave();
});
$('fClipRight')?.addEventListener('click', () => {
  const clips = filmState.film?.clips;
  const i = filmState.selectedClipIdx;
  if (!clips || i >= clips.length - 1) return;
  pushFilmUndo();
  [clips[i + 1], clips[i]] = [clips[i], clips[i + 1]];
  filmState.selectedClipIdx = i + 1;
  renderFilmStoryboard(); syncClipInspector(); scheduleFilmSave();
});
$('fClipDel')?.addEventListener('click', () => {
  const clips = filmState.film?.clips;
  const i = filmState.selectedClipIdx;
  if (!clips || !clips.length) return;
  pushFilmUndo();
  clips.splice(i, 1);
  filmState.selectedClipIdx = Math.max(0, Math.min(clips.length - 1, i));
  applyFilmUIFromState(); renderFilmStoryboard(); renderBeatRuler(); syncClipInspector(); scheduleFilmSave();
});
$('fBtnEditScene')?.addEventListener('click', () => {
  const cl = filmState.film?.clips?.[filmState.selectedClipIdx];
  if (cl?.sceneId && typeof window.openSceneInEditor === 'function') {
    window.openSceneInEditor(cl.sceneId);
  }
});

// Reference Audio Upload & Controls
const fAudioDrop = $('filmAudioDrop');
const fAudioInput = $('filmAudioInput');
if (fAudioDrop && fAudioInput) {
  fAudioDrop.addEventListener('click', () => fAudioInput.click());
  fAudioDrop.addEventListener('dragover', e => { e.preventDefault(); fAudioDrop.classList.add('dragover'); });
  fAudioDrop.addEventListener('dragleave', () => fAudioDrop.classList.remove('dragover'));
  fAudioDrop.addEventListener('drop', e => { e.preventDefault(); fAudioDrop.classList.remove('dragover'); if (e.dataTransfer.files[0]) uploadFilmAudio(e.dataTransfer.files[0]); });
  fAudioInput.addEventListener('change', e => { if (e.target.files[0]) uploadFilmAudio(e.target.files[0]); fAudioInput.value = ''; });
}

async function uploadFilmAudio(file) {
  if (!filmState.filmId) return;
  toast(`Uploader reference-lydspor '${file.name}'...`);
  try {
    const dataUrl = await fileToDataUrl(file);
    const res = await api(`/api/films/${filmState.filmId}/upload-audio`, {
      method: 'POST',
      body: JSON.stringify({ audioDataUrl: dataUrl, name: file.name }),
    });
    filmState.film = res.film;
    filmState.films = res.films;
    syncAudioElementFromFilm();
    renderFilmList();
    toast(`Reference-lydspor '${file.name}' klar ✓`);
  } catch (e) {
    toast('Lyd-upload fejlede: ' + e.message);
  }
}

$('fAudioOffset')?.addEventListener('change', e => {
  if (!filmState.film) return;
  pushFilmUndo();
  filmState.film.audio = filmState.film.audio || {};
  filmState.film.audio.offsetMs = Math.max(0, Math.round(parseFloat(e.target.value || 0) * 1000));
  scheduleFilmSave();
});
$('fAudioVol')?.addEventListener('input', e => {
  if (!filmState.film) return;
  filmState.film.audio = filmState.film.audio || {};
  filmState.film.audio.volume = parseFloat(e.target.value);
  if ($('fAudioVolVal')) $('fAudioVolVal').textContent = `${Math.round(filmState.film.audio.volume * 100)}%`;
  if ($('filmAudioEl')) $('filmAudioEl').volume = filmState.film.audio.volume;
  scheduleFilmSave();
});
$('fAudioMuteExport')?.addEventListener('change', e => {
  if (!filmState.film) return;
  filmState.film.audio = filmState.film.audio || {};
  filmState.film.audio.muteOnExport = e.target.checked;
  scheduleFilmSave();
});

// Unified Multi-Scene Film Export (Instagram H.264 MP4 or WebM)
async function recordFilmToWebmBlob(film, fps) {
  await ensureFilmScenesLoaded(film);
  const expC = document.createElement('canvas');
  expC.width = Number(film.width || 1080);
  expC.height = Number(film.height || 1920);
  const ectx = expC.getContext('2d');
  const mime = MediaRecorder.isTypeSupported('video/webm;codecs=vp9') ? 'video/webm;codecs=vp9' : 'video/webm';
  const rec = new MediaRecorder(expC.captureStream(fps), { mimeType: mime, videoBitsPerSecond: 14_000_000 });
  const chunks = [];
  const done = new Promise(resolve => {
    rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    rec.onstop = () => resolve(new Blob(chunks, { type: mime }));
  });
  window.pauseFilmPlayback();
  rec.start();
  const total = getFilmTotalMs(film);
  const stepMs = 1000 / fps;
  for (let t = 0; t <= total; t += stepMs) {
    renderFilmFrame(ectx, t, film);
    await new Promise(r => setTimeout(r, Math.max(10, Math.round(stepMs))));
  }
  rec.stop();
  return await done;
}

$('fExpWebm')?.addEventListener('click', async () => {
  const f = filmState.film;
  if (!f || !f.clips?.length || typeof MediaRecorder === 'undefined') {
    toast('Tilføj mindst ét klip til filmen først.');
    return;
  }
  const fps = parseInt($('fExpFps')?.value || '30', 10);
  const asp = (f.aspect || '9:16').replace(':', 'x');
  toast(`Optager samlet film (${asp}, ${fps} fps WebM)...`);
  const blob = await recordFilmToWebmBlob(f, fps);
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${f.id}_${asp}_${fps}fps.webm`;
  a.click();
  toast('Samlet film (WebM) klar ✓');
});

$('fExpMp4')?.addEventListener('click', async () => {
  const f = filmState.film;
  if (!f || !f.clips?.length) {
    toast('Add at least one scene clip to the film first.');
    return;
  }
  if (!state.system?.ffmpeg) {
    toast('Install ffmpeg on Mac for MP4 export: brew install ffmpeg');
    return;
  }
  toast(`Rendering deterministic 30 fps H.264 MP4 (${f.aspect || '9:16'})...`);
  try {
    const res = await api(`/api/films/${f.id}/render-mp4`, {
      method: 'POST',
      body: JSON.stringify({
        muteOnExport: $('fAudioMuteExport')?.checked !== false,
        showEasterEggs: filmState.showEasterEggs,
      }),
    });
    if (res.downloadUrl) {
      const a = document.createElement('a');
      a.href = res.downloadUrl;
      a.download = res.filename || `${f.id}_9x16.mp4`;
      a.click();
    }
    toast(`Instagram-ready H.264 MP4 rendered (${res.frames} frames) ✓`);
  } catch (e) {
    toast('MP4 render failed: ' + e.message);
  }
});

window.addEventListener('keydown', e => {
  if (!filmState.active) return;
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
  if (e.code === 'Space') { e.preventDefault(); toggleFilmPlay(); }
  else if (e.key.toLowerCase() === 'b') { e.preventDefault(); addBeatAtPlayhead(); }
});
