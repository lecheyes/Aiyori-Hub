/* Aiyori Hub — motor TTS unificado (edge-tts / kokoro-onnx / fallback Web Speech). */
'use strict';

(() => {
  let currentAudio = null;
  let currentUrl = null;
  let currentCtrl = null;
  let playSeq = 0;

  function stop() {
    playSeq++;
    if (currentCtrl) {
      try { currentCtrl.abort(); } catch { /* ignora */ }
      currentCtrl = null;
    }
    if (currentAudio) {
      try { currentAudio.pause(); currentAudio.src = ''; } catch { /* ignora */ }
      currentAudio = null;
    }
    if (currentUrl) {
      try { URL.revokeObjectURL(currentUrl); } catch { /* ignora */ }
      currentUrl = null;
    }
    if (window.speechSynthesis) {
      try { window.speechSynthesis.cancel(); } catch { /* ignora */ }
    }
  }

  function ttsCfg() {
    const cfg = window.AiyoriPrefs && window.AiyoriPrefs.config ? window.AiyoriPrefs.config() : null;
    return (cfg && cfg.tts) || {};
  }

  function browserSpeak(text, lang, speed) {
    if (!window.speechSynthesis) {
      if (window.AiyoriHub && window.AiyoriHub.toast) window.AiyoriHub.toast(window.t('a.no_speech'), 'bad');
      return { ok: false, engine: 'none' };
    }
    const u = new SpeechSynthesisUtterance(text);
    if (lang) u.lang = lang;
    if (speed) u.rate = Math.max(0.7, Math.min(1.35, Number(speed) || 1));
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(u);
    return { ok: true, engine: 'browser' };
  }

  async function playEndpoint(endpoint, payload, fallbackText, lang, speed) {
    const seq = ++playSeq;
    if (currentCtrl) { try { currentCtrl.abort(); } catch { /* ignora */ } currentCtrl = null; }
    if (currentAudio) { try { currentAudio.pause(); } catch { /* ignora */ } currentAudio = null; }
    if (currentUrl) { try { URL.revokeObjectURL(currentUrl); } catch { /* ignora */ } currentUrl = null; }
    if (window.speechSynthesis) { try { window.speechSynthesis.cancel(); } catch { /* ignora */ } }

    const cfg = ttsCfg();
    const eng = payload.engine || cfg.engine || 'edge';
    const effSpeed = speed || cfg.speed || 1.0;
    if (eng === 'browser') {
      if (!fallbackText) return { ok: false, engine: 'none' };
      return browserSpeak(fallbackText, lang, effSpeed);
    }

    const ctrl = new AbortController();
    currentCtrl = ctrl;
    const timer = setTimeout(() => ctrl.abort(), 7500);
    try {
      const r = await fetch(endpoint, {
        method: 'POST',
        signal: ctrl.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, speed: effSpeed, engine: eng }),
      });
      if (seq !== playSeq) return { ok: false, canceled: true };
      if (!r.ok) {
        let data = null;
        try { data = await r.json(); } catch { /* vazio */ }
        if (data && data.fallback === 'browser' && cfg.fallback !== false) {
          return browserSpeak(data.sample || fallbackText, lang, effSpeed);
        }
        if (cfg.fallback !== false && fallbackText) return browserSpeak(fallbackText, lang, effSpeed);
        return { ok: false, error: (data && data.detail) || `HTTP ${r.status}` };
      }
      const blob = await r.blob();
      if (seq !== playSeq) return { ok: false, canceled: true };
      const url = URL.createObjectURL(blob);
      currentUrl = url;
      const audio = new Audio(url);
      currentAudio = audio;
      const cleanup = () => {
        if (currentAudio === audio) currentAudio = null;
        if (currentUrl === url) { URL.revokeObjectURL(url); currentUrl = null; }
      };
      audio.addEventListener('ended', cleanup, { once: true });
      audio.addEventListener('error', cleanup, { once: true });
      await audio.play();
      return { ok: true, engine: r.headers.get('X-TTS-Engine') || eng };
    } catch {
      if (seq !== playSeq) return { ok: false, canceled: true };
      if (cfg.fallback !== false && fallbackText) return browserSpeak(fallbackText, lang, effSpeed);
      return { ok: false };
    } finally {
      clearTimeout(timer);
      if (currentCtrl === ctrl) currentCtrl = null;
    }
  }

  function speakText(text, lang, opts = {}) {
    const clean = String(text || '').trim();
    if (!clean) return Promise.resolve({ ok: false });
    return playEndpoint('/api/tts/speak', { text: clean, lang, voice: opts.voice, engine: opts.engine }, clean, lang, opts.speed);
  }

  function previewVoice(lang, voice, opts = {}) {
    return playEndpoint('/api/tts/preview', { lang, voice, engine: opts.engine, text: opts.sample }, opts.sample || '', lang, opts.speed);
  }

  window.AiyoriTTS = { speakText, previewVoice, stop };
})();
