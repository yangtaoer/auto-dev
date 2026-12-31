const {test} = require('node:test');
const assert = require('node:assert/strict');
const {snapshot, audible} = require('../../app/static/voice.js');
const {wav, insert} = require('../../app/static/dictation.js');

test('fallback WAV preserves the recorded signed PCM samples', () => {
  const data = Buffer.from(wav(Int16Array.of(-32767, -256, 0, 629, 32767)));
  assert.equal(data.readUInt32LE(40), 10);
  assert.deepEqual([...Array(5)].map((_,i) => data.readInt16LE(44+i*2)), [-32767,-256,0,629,32767]);
});

test('worklet resamples continuous input, flushes the tail once and stops', () => {
  const vm = require('node:vm'), fs = require('node:fs');
  const code = fs.readFileSync(require.resolve('../../app/static/voice-recorder.js'), 'utf8');
  for (const rate of [44100, 48000]) {
    const messages = [];
    let Recorder;
    vm.runInNewContext(code, {
      sampleRate: rate, AudioWorkletProcessor: class { port = {postMessage: m => messages.push(m)}; },
      registerProcessor: (name, ctor) => {assert.equal(name,'voice-recorder'); Recorder=ctor;},
    });
    const rec = new Recorder();
    const samples = new Float32Array(rate*1.25).fill(.5);
    for(let n=0;n<samples.length;n+=128) rec.process([[samples.subarray(n,n+128)]]);
    rec.port.onmessage();
    assert.equal(messages.pop(), null);
    assert.equal(messages.length, 13);
    assert.equal(messages.reduce((n,b) => n+b.byteLength,0), 40000);
    assert.equal(new Int16Array(messages[0])[0], 16384);
    assert.equal(rec.process([[samples]]), false);
  }
});

test('microphone audio is clipped, bounded and framed as PCM16 mono', () => {
  const data = Buffer.from(wav(Float32Array.of(-2, 0, 1.1)));
  assert.equal(data.toString('ascii',0,4),'RIFF');
  assert.equal(data.readUInt32LE(24),16000);
  assert.equal(data.readUInt32LE(40),6);
  assert.equal(data.readInt16LE(44),-32767);
  assert.equal(data.readInt16LE(48),32767);
  assert.equal(wav(new Float32Array(16000*121)).byteLength,3840044);
});

test('dictation preserves existing text, only fires input, and respects length', () => {
  const events = [];
  const field = {isConnected:true, maxLength:12, value:'已有草稿',getClientRects:()=>[{}],
    setRangeText(text,a,b){this.value=this.value.slice(0,a)+text+this.value.slice(b);},
    dispatchEvent(event){events.push(event.type);}};
  assert.equal(insert(field,'补充',2),true);
  assert.equal(field.value,'已有\n补充草稿');
  assert.equal(insert(field,'字数过长拒绝插入',2),false);
  field.disabled=true;
  assert.equal(insert(field,'无效',2),false);
  assert.deepEqual(events,['input']);
});

test('login baseline and unchanged tasks are silent', () => {
  const data = [{id:'a', status:'failed'}];
  const first = snapshot(null, data);
  assert.equal(first.cue, undefined);
  assert.equal(snapshot(first.states, data).cue, undefined);
  assert.equal(snapshot(first.states, [{id:'a',status:'delivered'}]).cue, 'delivered');
});

test('only known states or one batch cue reach the voice service', () => {
  const last = new Map();
  assert.equal(snapshot(last, [{id:'a',status:'private title'}]).cue, undefined);
  assert.equal(snapshot(last, [{id:'a',status:'waiting_input'}, {id:'b',status:'delivered'}]).cue, 'batch');
});

test('mute and night settings apply at the local hour boundaries', () => {
  const prefs = {enabled:true, volume:60, quiet:true};
  for (const hour of [22,23,0,7]) assert.equal(audible(prefs,hour), false);
  for (const hour of [8,21]) assert.equal(audible(prefs,hour), true);
  assert.equal(audible({...prefs,enabled:false},10),false);
  assert.equal(audible({...prefs,volume:0},10),false);
});
