const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function environment() {
  const frames = new Map();
  let time = 0, id = 0;
  const document = {hidden: false, documentElement: {dataset: {motion: 'full'}}};
  const context = {
    document, window: {}, matchMedia: () => ({matches:false}), performance:{now:()=>time},
    requestAnimationFrame(callback) { frames.set(++id,callback); return id; },
    cancelAnimationFrame(key) { frames.delete(key); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../../app/static/intake-typing.js'),'utf8'), context);
  return {
    document, frames, Writer:context.window.StoryWriter,
    element() {
      return {textContent:'', style:{removeProperty(name){if(name==='min-height')delete this.minHeight;}},
        offsetHeight:48, classList:{add(){},remove(){},replace(){}}};
    },
    step(ms=17) {
      time+=ms;
      const batch = [...frames.values()];
      frames.clear();
      batch.forEach(callback=>callback(time));
    },
  };
}

test('intake paces snapshots, resumes the visible prefix, and then types the question', () => {
  const env=environment(), el=env.element(), writer=new env.Writer();
  const answer='已经整理好在线统计的导出逻辑，需要进一步核实权限。';
  writer.snapshot(el, answer.slice(0,10));
  assert.equal(el.textContent,'');
  env.step(34);
  assert.equal(el.textContent,answer.slice(0,1));
  writer.snapshot(el, answer);
  writer.snapshot(el, answer);
  assert.equal(env.frames.size,1);
  env.step(5000);
  assert.ok(el.textContent.length<=3);
  const reply=env.element(), title=env.element();
  let completed=0;
  writer.start([{el:reply,text:answer},{el:title,text:'按什么权限？'}],el.textContent,()=>completed++);
  assert.equal(reply.textContent,el.textContent);
  assert.equal(title.textContent,'');
  let prior=reply.textContent;
  for(let i=0;i<200&&env.frames.size;i++) {
    env.step();
    const visible=reply.textContent+title.textContent;
    assert.ok(visible.startsWith(prior));
    assert.ok(visible.length-prior.length<=2);
    prior=visible;
  }
  assert.equal(prior,answer+'按什么权限？');
  assert.equal(completed,1);
  assert.equal(env.frames.size,0);
});

test('intake keeps graphemes intact, respects motion settings and cancels stale work', () => {
  const env=environment(), el=env.element(), writer=new env.Writer();
  writer.snapshot(el,'👩‍💻第一轮');
  env.step(35);
  assert.equal(el.textContent,'👩‍💻');
  writer.cancel();
  env.step();
  assert.equal(el.textContent,'👩‍💻');
  env.document.documentElement.dataset.motion='static';
  writer.start([{el,text:'静止模式'}]);
  assert.equal(el.textContent,'静止模式');
  assert.equal(env.frames.size,0);
  env.document.documentElement.dataset.motion='full';
  writer.start([{el,text:'切到后台后完整显示'}]);
  env.document.hidden=true;
  env.step();
  assert.equal(el.textContent,'切到后台后完整显示');
  assert.equal(env.frames.size,0);
});

test('draft pacing preserves space, flushes immediately on interaction and never forces a reader to scroll', () => {
  const env=environment(), el=env.element(), second=env.element();
  const writer=new env.Writer({draft:true, follow:()=>false, scroll(){assert.fail('reader moved');}});
  writer.start([{el,text:'甲'.repeat(1600)},{el:second,text:'下一项'}]);
  assert.equal(el.style.minHeight,'48px');
  env.step(600);
  assert.equal(el.textContent.length,6);
  writer.finish();
  assert.equal(el.textContent.length,1600);
  assert.equal(second.textContent,'下一项');
  assert.equal(el.style.minHeight,undefined);
  assert.equal(env.frames.size,0);
});
