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
      view.setInt16(44+i*2, Math.round(Math.max(-1,Math.min(1,samples[i]))*32767), true);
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
  let current;
  function release(job) {
    clearInterval(job.timer);
    job.stream?.getTracks().forEach(track => track.stop());
    job.stream = null;
  }
  function cancel() {
    const job = current;
    current = null;
    if (job) {
      if (job.recorder?.state === 'recording') job.recorder.stop();
      release(job);
      job.abort?.abort();
      job.chunks.length = 0;
    }
    el('recovery').value = '';
    dialog.close();
  }
  function message(info, fail=false) {
    el('info').textContent = info;
    el('info').dataset.error = String(fail);
  }
  async function send(job) {
    if (current !== job || job.abort) return;
    release(job);
    el('submit').disabled = true;
    el('stop').disabled = true;
    message('千问正在识别，文字会填入原输入框…');
    const abort = job.abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), 95000);
    try {
      if (!job.wav) {
        // The recorder container varies by browser. Decode locally, then downmix
        // and resample offline. Only a bounded mono WAV goes to the server.
        const decoder = new OfflineAudioContext(1,1,rate);
        const audio = await decoder.decodeAudioData(await new Blob(job.chunks).arrayBuffer());
        if (audio.length < rate/2) throw Error('录音太短，请至少说半秒。');
        const mixer = new OfflineAudioContext(1, Math.min(audio.length,rate*limit),rate);
        const source = mixer.createBufferSource();
        source.buffer = audio;
        source.connect(mixer.destination);
        source.start();
        job.wav = wav((await mixer.startRendering()).getChannelData(0));
        job.chunks.length = 0;
      }
      if (current !== job) return;
      const response = await fetch('/api/voice/transcribe', {
        method:'POST', body:job.wav, headers:{'Content-Type':'audio/wav'},
        cache:'no-store', credentials:'same-origin', signal:abort.signal,
      });
      const result = await response.json();
      if (!response.ok || !result.text) throw Error(typeof result.detail === 'string' ? result.detail : '未识别出语音。');
      if (current !== job) return;
      const {field,at,before,path} = job;
      if (path !== location.href || before !== field.value || !insert(field, result.text, at)) {
        el('recovery').value = result.text;
        el('recovery').hidden = false;
        message('原输入框已变化或字数超限，请复制识别结果。');
        el('cancel').textContent = '关闭';
        el('recovery').select();
        return;
      }
      cancel();
      field.focus();
    } catch(error) {
      if (current !== job) return;
      job.abort = null;
      el('submit').disabled = !job.wav;
      message(abort.signal.aborted ? '识别超时，请重试。' : error.name === 'Error' ? error.message : '录音处理失败，请检查网络或重新录音。', true);
    } finally { clearTimeout(timer); }
  }
  function finish(submit) {
    const job = current;
    if (!job) return;
    if (job.recorder?.state === 'recording') {
      job.submit = submit;
      el('stop').disabled = el('submit').disabled = true;
      job.recorder.stop();
      release(job);
    } else if (submit && job.chunks.length + (job.wav ? 1 : 0)) send(job);
  }
  async function begin(field) {
    if (current || !field || field.disabled || field.readOnly) return;
    window.autoDevVoice?.stop();
    const at = field.selectionEnd || field.value.length;
    const job = current = {field,at,before:field.value,path:location.href,chunks:[]};
    el('cancel').textContent = '取消';
    el('recovery').hidden = true;
    el('time').value = 0;
    el('submit').disabled = el('stop').disabled = true;
    message('正在连接麦克风…');
    dialog.showModal();
    try {
      if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw Error('unavailable');
      const stream = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true}});
      job.stream = stream;
      if (current !== job) return release(job);
      const rec = job.recorder = new MediaRecorder(stream);
      rec.ondataavailable = e => { if (job === current && e.data.size) job.chunks.push(e.data); };
      rec.onstop = () => {
        release(job);
        if (job !== current || job.failed) return;
        el('stop').disabled = true;
        el('submit').disabled = false;
        message('已停止录音 · ' + el('time').value + ' 秒');
        if (job.submit) send(job);
      };
      rec.onerror = () => {
        release(job);
        job.failed = true;
        if (job === current) {
          el('submit').disabled = el('stop').disabled = true;
          message('麦克风连接中断，请取消后重试。',true);
        }
      };
      rec.start(1000);
      const start = performance.now();
      el('submit').disabled = el('stop').disabled = false;
      const tick = () => {
        const seconds = Math.floor((performance.now()-start)/1000);
        el('time').value = seconds;
        message('正在录音 · ' + seconds + ' / 120 秒');
        if (seconds >= limit) finish(false);
      };
      tick();
      job.timer = setInterval(tick,250);
    } catch (error) {
      release(job);
      if (current === job) message(error.message === 'unavailable' ? '请用支持录音的浏览器，通过 HTTPS 打开工作台。' :
        '无法使用麦克风，请检查设备及浏览器录音权限。',true);
    }
  }
  el('stop').onclick = () => finish(false);
  el('submit').onclick = () => finish(true);
  el('cancel').onclick = cancel;
  dialog.addEventListener('cancel', e => {e.preventDefault();cancel();});
  dialog.addEventListener('close', () => {if (current && !dialog.open) cancel();});
  window.addEventListener('pagehide', cancel);
  document.addEventListener('visibilitychange', () => {if (document.hidden) finish(false);});

  function mic() {
    const button = document.createElement('button');
    button.className = 'voice-mic';
    button.type = 'button';
    button.title = '语音输入 · 千问 3.1';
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
