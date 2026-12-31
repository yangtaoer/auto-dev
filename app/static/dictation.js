(() => {
  'use strict';
  const rate = 16000, limit = 120;
  function wav(samples) {
    const size = Math.min(rate * limit, samples.length);
    const data = new ArrayBuffer(44 + size * 2), view = new DataView(data);
    const ascii = (offset, value) => [...value].forEach((ch,i) => view.setUint8(offset+i, ch.charCodeAt(0)));
    const word = (offset, value) => view.setUint32(offset, value, true);
    ascii(0,'RIFF'); word(4,36 + 2 * size); ascii(8,'WAVEfmt '); word(16,16);
    word(20,0x00010001); word(24,rate); word(28,rate*2); word(32,0x00100002);
    ascii(36,'data'); word(40,size*2);
    for (let i=0; i<size; i++) {
      view.setInt16(44+i*2, samples instanceof Int16Array ? samples[i] : Math.round(Math.max(-1,Math.min(1,samples[i]))*32767), true);
    }
    return data;
  }
  function insert(field, text, at) {
    if (!field?.isConnected || field.disabled || field.readOnly || !field.getClientRects().length) return false;
    const addition = (at && !/\s$/.test(field.value.slice(0,at)) ? '\n' : '') + text;
    if (field.maxLength >= 0 && addition.length + field.value.length > field.maxLength) return false;
    field.setRangeText(addition, at, at, 'end');
    field.dispatchEvent(new Event('input', {bubbles:true}));
    return true;
  }
  if (typeof module === 'object' && module.exports) {
    module.exports = {wav, insert};
    return;
  }
  const el = id => document.getElementById('dictation-' + id);
  const dialog = document.getElementById('dictation');
  if (!dialog || !window.__USER__) return;
  const worklet = new URL('voice-recorder.js', document.currentScript.src);
  worklet.search = new URL(document.currentScript.src).search;
  let current;
  function message(info, fail=false) {
    el('info').textContent = info;
    el('info').dataset.error = String(fail);
  }
  function preview(text) {
    const area = el('preview');
    area.textContent = text;
    area.scrollTop = area.scrollHeight;
  }
  function release(job) {
    clearInterval(job.timer);
    clearTimeout(job.flushTimer);
    job.stream?.getTracks().forEach(track => track.stop());
    job.stream = null;
    job.node?.disconnect();
    job.context?.close().catch(() => {});
    job.context = null;
  }
  function closeStream(job) {
    clearTimeout(job.timeout);
    if (job.socket) {
      job.socket.onclose = job.socket.onmessage = job.socket.onopen = null;
      job.socket.close();
      job.socket = null;
    }
  }
  function cancel() {
    const job = current;
    current = null;
    if (job) {
      closeStream(job);
      release(job);
      job.abort?.abort();
      job.audio = null;
    }
    el('recovery').value = '';
    preview('');
    dialog.close();
  }
  function failed(job, info) {
    if (job !== current) return;
    closeStream(job);
    release(job);
    message(info, true);
    if (!el('preview').textContent) preview('未获得文字');
    el('cancel').textContent = '关闭';
    el('submit').disabled = true;
  }
  function deliver(job, text) {
    if (current !== job || !job.finished) return;
    closeStream(job);
    const {field, at, before, path} = job;
    if (path !== location.href || before !== field.value || !insert(field, text, at)) {
      el('preview').hidden = true;
      el('recovery').hidden = false;
      el('recovery').value = text;
      el('cancel').textContent = '关闭';
      message('草稿有变动或字数超限，请复制文字。');
      el('recovery').select();
      return;
    }
    cancel();
    field.focus();
  }
  async function fallback(job) {
    closeStream(job);
    if (current !== job || !job.finished || job.abort) return;
    job.abort = new AbortController();
    const timer = setTimeout(() => job.abort.abort(), 95000);
    try {
      const recording = wav(job.audio.subarray(0, job.length));
      const response = await fetch('/api/voice/transcribe', {
        method:'POST', body:recording, headers:{'Content-Type':'audio/wav'},
        cache:'no-store', credentials:'same-origin', signal:job.abort.signal,
      });
      if (!response.ok) return failed(job, '识别失败，请重试。');
      const {text} = await response.json();
      if (typeof text !== 'string' || !text.trim()) return failed(job, '未听清，请重试。');
      deliver(job, text);
    } catch { failed(job, '识别失败，请重试。'); }
    finally { clearTimeout(timer); }
  }
  function send(job) {
    const socket = job.socket;
    if (socket?.readyState !== WebSocket.OPEN) return;
    while (job.sent < job.length) {
      const end = Math.min(job.sent + 1600, job.length);
      socket.send(job.audio.subarray(job.sent,end));
      job.sent = end;
    }
    if (job.finished) socket.send('finish');
  }
  function connect(job) {
    try {
      const url = new URL('/api/voice/live', location.href);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = job.socket = new WebSocket(url);
      socket.onopen = () => send(job);
      socket.onclose = () => fallback(job);
      socket.onmessage = event => {
        if (job !== current || socket !== job.socket) return;
        let packet;
        try { packet = JSON.parse(event.data); }
        catch { return fallback(job); }
        if (packet.type === 'partial') preview(packet.text);
        else if (packet.type === 'final' && packet.text) deliver(job, packet.text);
        else if (packet.type === 'error') failed(job, '未听清，请重试。');
        else fallback(job);
      };
    } catch { closeStream(job); }
  }
  function drain(job) {
    if (current !== job || job.finished) return;
    job.finished = true;
    release(job);
    if (job.length < rate / 2) return failed(job, '录音太短，请重试。');
    if (!job.socket) return fallback(job);
    job.timeout = setTimeout(() => fallback(job), 22500);
    send(job);
  }
  function finish() {
    const job = current;
    if (!job || job.stopping || !job.node) return;
    job.stopping = true;
    el('submit').disabled = true;
    message('正在整理…');
    job.node.port.postMessage('stop');
    job.stream.getTracks().forEach(track => track.stop());
    job.flushTimer = setTimeout(() => drain(job), 350);
  }
  async function begin(field) {
    if (current || !field || field.disabled || field.readOnly) return;
    window.autoDevVoice?.stop();
    const at = field.selectionEnd ?? field.value.length;
    const job = current = {field, at, before:field.value, path:location.href,
      audio:new Int16Array(rate*limit), length:0, sent:0};
    el('cancel').textContent = '取消';
    el('recovery').hidden = true;
    el('preview').hidden = false;
    el('time').textContent = '0:00';
    el('submit').disabled = true;
    message('准备中…');
    dialog.showModal();
    try {
      const context = job.context = new AudioContext();
      await context.resume();
      if (current !== job) return;
      const stream = job.stream = await navigator.mediaDevices.getUserMedia({
        audio:{channelCount:1, echoCancellation:true, noiseSuppression:true},
      });
      if (current !== job) return release(job);
      await context.audioWorklet.addModule(worklet.href);
      if (current !== job) return release(job);
      const node = job.node = new AudioWorkletNode(context,'voice-recorder',
        {channelCount:1,channelCountMode:'explicit',numberOfOutputs:1,outputChannelCount:[1]});
      node.port.onmessage = ({data}) => {
        if (current !== job || job.finished) return;
        if (data === null) return drain(job);
        const chunk = new Int16Array(data).subarray(0,job.audio.length-job.length);
        job.audio.set(chunk,job.length);
        job.length += chunk.length;
        if (job.length >= rate / 2 && !job.stopping) el('submit').disabled = false;
        send(job);
        if (job.length === job.audio.length) finish();
      };
      node.onprocessorerror = () => failed(job,'录音中断，请重试。');
      stream.getAudioTracks()[0].onended = () => { if (job === current) finish(); };
      connect(job);
      context.createMediaStreamSource(stream).connect(node);
      node.connect(context.destination);
      const start = performance.now();
      message('正在聆听');
      job.timer = setInterval(() => {
        const seconds = Math.floor((performance.now()-start)/1000);
        el('time').textContent = Math.floor(seconds/60) + ':' + String(seconds%60).padStart(2,'0');
        if (seconds >= limit) finish();
      },250);
    } catch { failed(job,'无法使用麦克风，请检查录音权限。'); }
  }
  el('submit').onclick = finish;
  el('cancel').onclick = cancel;
  dialog.addEventListener('cancel', e => { e.preventDefault(); cancel(); });
  dialog.addEventListener('close', () => { if (current && !dialog.open) cancel(); });
  window.addEventListener('pagehide', cancel);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && current) current.node ? finish() : cancel();
  });

  function mic() {
    const button = document.createElement('button');
    button.className = 'voice-mic';
    button.type = 'button';
    button.title = '语音输入';
    button.setAttribute('aria-label', '语音输入');
    button.setAttribute('aria-haspopup', 'dialog');
    button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v1a7 7 0 0 0 14 0v-1M12 18v4m-3 0h6"/></svg><span>语音输入</span>';
    return button;
  }
  for (const [id,anchor] of [['query','#attach'], ['qa-question','.qa-attach-actions']]) {
    const field = document.getElementById(id), target = document.querySelector(anchor);
    if (!target || !field) continue;
    const button = mic();
    target.after(button);
    button.onclick = () => begin(field);
    const update = () => {button.disabled = field.disabled || field.readOnly;};
    update();
    new MutationObserver(update).observe(field,{attributes:true,attributeFilter:['disabled','readonly']});
  }
  // Other long editors (including dynamically mounted forms) share one focus control.
  const floating = mic();
  floating.classList.add('voice-floating');
  let focused;
  function position() {
    if (!focused) return;
    if (!focused.isConnected || !focused.getClientRects().length || focused.disabled || focused.readOnly) {
      floating.remove();
      focused = null;
      return;
    }
    const rect = focused.getBoundingClientRect();
    floating.style.left = Math.round(rect.right - 40) + 'px';
    floating.style.top = Math.round(rect.top + 4) + 'px';
  }
  document.addEventListener('focusin', ({target}) => {
    if (target === floating) return;
    floating.remove();
    focused = null;
    if (!target.matches('textarea:not([readonly]):not([disabled]):not(#query):not(#qa-question)')) return;
    focused = target;
    (target.closest('dialog') || document.body).append(floating);
    position();
  });
  floating.onpointerdown = e => e.preventDefault();
  floating.onclick = () => begin(focused);
  window.addEventListener('scroll',position,true);
  window.addEventListener('resize',position);
  document.addEventListener('pointerdown', e => {
    if (focused && e.target !== focused && !floating.contains(e.target)) {floating.remove();focused=null;}
  },true);
})();
