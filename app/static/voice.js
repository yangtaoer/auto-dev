(() => {
  'use strict';
  const alerts = new Set(['delivered', 'waiting_merge', 'waiting_input', 'waiting_approval',
    'waiting_retry', 'waiting_stage_recovery', 'waiting_analysis_sync', 'failed', 'rejected']);
  function snapshot(last, tasks) {
    const states = new Map(), changes = [];
    for (const {id, status} of tasks.slice(0, 100)) {
      states.set(id, status);
      if (last && last.get(id) !== status && alerts.has(status)) changes.push(status);
    }
    return {states, cue: changes.length > 1 ? 'batch' : changes[0]};
  }
  const audible = (prefs, hour) => prefs.enabled && prefs.volume > 0 && (!prefs.quiet || (hour >= 8 && hour < 22));
  if (typeof module === 'object' && module.exports) {
    module.exports = {snapshot, audible};
    return;
  }

  const user = window.__USER__;
  const el = id => document.getElementById('voice-' + id);
  const panel = el('panel'), trigger = el('open'), choices = el('choices');
  if (!user || !panel || !trigger || window.autoDevDesktop) return;
  const key = 'autodev.voice.' + user.id;
  const prefs = {enabled:false, quiet:false, volume:65};
  let context, gain, playing, request, sample = false, settings, loading, saving = false;
  let previous, timer, poll, generation = 0, release;
  let reading;
  function status(message, error = false) {
    el('status').textContent = message;
    el('status').dataset.error = String(error);
  }
  function read() {
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      prefs.enabled = saved?.enabled === true;
      prefs.quiet = saved?.quiet === true;
      prefs.volume = Number.isInteger(saved?.volume) ? Math.max(0, Math.min(100, saved.volume)) : 65;
    } catch { /* Use the in-memory settings if storage is disabled. */ }
    el('enabled').checked = prefs.enabled;
    el('quiet').checked = prefs.quiet;
    el('volume').value = prefs.volume;
    refresh();
  }
  function refresh() {
    el('percent').textContent = prefs.volume + '%';
    if (gain) gain.gain.value = prefs.volume / 100;
    trigger.dataset.active = String(prefs.enabled);
    trigger.title = '语音与提醒 · ' + (prefs.enabled ? '已开启' : '已关闭');
    el('preview').disabled = !settings?.configured || saving;
    el('preview').querySelector('span').textContent = sample ? '停止试听' : '试听音色';
    if (choices) {
      el('save').disabled = !settings?.configured || saving || selected() === settings?.voice;
      el('admin').disabled = saving;
    }
  }
  const selected = () => choices?.querySelector(':checked')?.value;
  function stop() {
    if (reading) {
      reading.textContent = '千问朗读';
      reading = null;
    }
    request?.abort();
    request = null;
    if (playing) {
      playing.onended = null;
      playing.stop();
      playing.disconnect();
      playing = null;
    }
    sample = false;
    refresh();
  }
  function unlock() {
    if (!context) {
      context = new AudioContext();
      gain = context.createGain();
      gain.gain.value = prefs.volume / 100;
      gain.connect(context.destination);
    }
    if (context.state === 'suspended') return context.resume();
  }
  function activate() {
    if (prefs.enabled && context?.state !== 'running') {
      try { Promise.resolve(unlock()).then(() => {
        if (prefs.enabled && context?.state === 'running' && !poll) watch();
      }).catch(() => {}); } catch { /* Report playback errors on preview. */ }
    }
  }
  for (const event of ['pointerdown','keydown','touchend']) {
    document.addEventListener(event, activate, {passive:true, capture:true});
  }
  async function api(url, method, body, abort) {
    const response = await fetch(url, {
      method, cache:'no-store', credentials:'same-origin',
      headers:body ? {'Content-Type':'application/json'} : {},
      body:body ? JSON.stringify(body) : undefined, signal:abort.signal,
    });
    if (!response.ok) {
      const problem = await response.json().catch(() => ({}));
      throw Error(typeof problem.detail === 'string' ? problem.detail : '语音服务暂时不可用，请稍后再试。');
    }
    return response;
  }
  async function play(cue) {
    const preview = cue === 'preview';
    if (document.getElementById('dictation')?.open || (!preview && (reading || sample || !audible(prefs, new Date().getHours())))) return;
    if (prefs.volume === 0) return status('请先调高提醒音量。', true);
    stop();
    const active = request = new AbortController();
    const timeout = setTimeout(() => active.abort(), 18000);
    sample = preview;
    refresh();
    if (preview) status('正在准备千问语音…');
    try {
      if (preview || cue.startsWith('greet-')) await unlock();
      if (context?.state !== 'running' || request !== active) throw Error('请点击页面后再试听。');
      const response = await api('/api/voice/play', 'POST', {cue, voice:preview ? selected() : undefined}, active);
      const buffer = await context.decodeAudioData(await response.arrayBuffer());
      if (request !== active) return;
      if (!preview && !audible(prefs, new Date().getHours())) return stop();
      playing = context.createBufferSource();
      playing.buffer = buffer;
      playing.connect(gain);
      playing.onended = () => {
        if (request !== active) return;
        playing.disconnect();
        playing = request = null;
        sample = false;
        if (preview) status('试听完成。');
        refresh();
      };
      playing.start();
      if (preview) status('正在试听…');
    } catch (error) {
      if (request !== active) return;
      stop();
      if (preview) status(active.signal.aborted ? '响应超时，请重试。' : error.message, true);
      else trigger.title = '语音未播放 · 点击检查设置';
    } finally { clearTimeout(timeout); }
  }

  // One polling tab per account. Reacquiring the lock starts a fresh baseline.
  function stopWatching() {
    generation++;
    clearTimeout(timer);
    poll?.abort();
    poll = null;
    release?.();
    release = previous = null;
  }
  function watch() {
    stopWatching();
    if (!prefs.enabled || context?.state !== 'running' || user.permissions?.dashboard === false) return;
    const epoch = generation;
    async function tick() {
      if (epoch !== generation) return;
      const controller = poll = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 10000);
      try {
        const response = await api('/api/desktop/pulse', 'GET', null, controller);
        const data = await response.json();
        if (epoch !== generation) return;
        if (data.account !== user.id || data.role !== user.role ||
            data.permission_revision !== user.permission_revision) {
          stopWatching();
          stop();
          return;
        }
        const next = snapshot(previous, data.tasks);
        previous = next.states;
        if (next.cue && context?.state === 'running') play(next.cue);
      } catch { /* Keep the last successful snapshot through network interruptions. */ }
      finally {
        clearTimeout(timeout);
        if (epoch === generation) timer = setTimeout(tick, 15000);
      }
    }
    if (!navigator.locks) return tick();
    navigator.locks.request(key, () => {
      if (epoch !== generation) return;
      tick();
      return new Promise(done => { release = done; });
    }).catch(() => { if (epoch === generation) tick(); });
  }

  function render(data) {
    settings = data;
    el('current').textContent = '当前音色 · ' + data.label;
    if (choices) {
      choices.replaceChildren(...data.voices.map(({id, label, style}) => {
        const item = document.createElement('label'), title = document.createElement('b');
        const description = document.createElement('small'), radio = document.createElement('input');
        title.textContent = label;
        description.textContent = style;
        radio.type = 'radio';
        radio.name = 'platform-voice';
        radio.value = id;
        radio.checked = data.voice === id;
        item.append(title, description, radio);
        return item;
      }));
    }
    refresh();
    if (!data.configured) status('语音服务尚未配置，请联系管理员。', true);
  }
  async function open() {
    if (panel.open) return;
    settings = null;
    status('');
    el('current').textContent = '正在读取音色…';
    choices?.replaceChildren();
    refresh();
    panel.showModal();
    const controller = loading = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await api(choices ? '/api/admin/voice-settings' : '/api/voice', 'GET', null, controller);
      const data = await response.json();
      if (controller === loading) render(data);
    } catch {
      if (controller === loading) {
        el('current').textContent = '读取失败';
        status('无法读取音色，请关闭后重试。', true);
      }
    } finally { clearTimeout(timeout); }
  }
  trigger.onclick = open;
  if (choices) {
    if (el('manage')) el('manage').onclick = open;
    choices.onchange = () => { stop(); status(selected() === settings.voice ? '' : '仅试听，尚未更改平台音色。'); };
    el('save').onclick = async () => {
      if (saving || !selected()) return;
      saving = true;
      stop();
      status('正在验证并保存音色…');
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 20000);
      try {
        const response = await api('/api/admin/voice-settings', 'PUT', {voice:selected()}, controller);
        render(await response.json());
        status('已保存，网页和 Windows 将使用「' + settings.label + '」。');
      } catch (error) { status(controller.signal.aborted ? '保存超时，请重新打开核对。' : error.message, true); }
      finally { clearTimeout(timeout); saving = false; refresh(); }
    };
  }
  el('close').onclick = () => panel.close();
  panel.onclose = () => {
    loading?.abort();
    loading = null;
    if (sample) stop();
  };
  el('preview').onclick = () => {
    if (!sample) return play('preview');
    stop();
    status('试听已停止。');
  };
  for (const name of ['enabled','quiet','volume']) {
    el(name).oninput = () => {
      prefs[name] = name === 'volume' ? el(name).valueAsNumber : el(name).checked;
      if (name === 'enabled') { activate(); watch(); }
      if (!audible(prefs, new Date().getHours()) && (!sample || prefs.volume === 0)) stop();
      refresh();
      try { localStorage.setItem(key, JSON.stringify(prefs)); }
      catch { status('浏览器未允许保存，仅本页生效。', true); }
    };
  }
  window.addEventListener('storage', event => {
    if (event.key === key) { stop(); read(); watch(); }
  });
  window.addEventListener('pagehide', () => { stopWatching(); stop(); });
  window.addEventListener('pageshow', event => { if (event.persisted) { read(); watch(); } });
  function addReader(host, text) {
    const button = document.createElement('button');
    button.className = 'voice-read';
    button.type = 'button';
    button.title = '将这条回复的正文发送至阿里云千问 3.1 朗读';
    button.textContent = '千问朗读';
    host.append(button);
    button.onclick = async () => {
      const cancel = reading === button;
      stop();
      if (cancel) return;
      if (!prefs.volume) return open().then(() => status('请先调高提醒音量。', true));
      const active = request = new AbortController();
      reading = button;
      button.textContent = '停止朗读';
      try {
        await unlock();
        const clean = text.replace(/\x60{3}[\s\S]*?\x60{3}|~~~[\s\S]*?~~~/g,'').replace(/[*#\x60]/g,'').trim();
        const parts = clean.match(/[\s\S]{24,49}[。？！；，\n]|[\s\S]{1,50}/gu) || [];
        if (!parts.length) throw Error('没有可朗读的正文。');
        for (const part of parts) {
          if (active.signal.aborted || !button.isConnected) break;
          const timer = setTimeout(() => active.abort(), 20000);
          try {
            const response = await api('/api/voice/read', 'POST', {text:part}, active);
            const audio = await context.decodeAudioData(await response.arrayBuffer());
            if (active.signal.aborted || !button.isConnected) break;
            clearTimeout(timer);
            const source = playing = context.createBufferSource();
            source.buffer = audio;
            source.connect(gain);
            await new Promise(done => {
              source.onended = done;
              active.signal.addEventListener('abort', done, {once:true});
              source.start();
            });
            source.disconnect();
            if (playing === source) playing = null;
          } finally { clearTimeout(timer); }
        }
      } catch (error) {
        if (request === active) {
          button.title = error.message;
          button.textContent = '重试朗读';
          reading = null;
        }
      } finally { if (request === active) stop(); }
    };
  }
  window.autoDevVoice = Object.freeze({greet: index => play('greet-' + index), addReader, stop});
  read();
  watch();
})();
