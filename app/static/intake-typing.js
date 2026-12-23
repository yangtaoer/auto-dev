/* Stream snapshots can arrive several words at a time. Pace the visible text
   by elapsed frame time, not by request count, and reuse already painted text. */
(() => {
  'use strict';
  const segmenter=typeof Intl.Segmenter==='function'?new Intl.Segmenter('zh',{granularity:'grapheme'}):null;
  const split=text=>segmenter?Array.from(segmenter.segment(text),item=>item.segment):Array.from(text);
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  const immediate=()=>document.hidden||reduced.matches||document.documentElement.dataset.motion!=='full';

  class StoryWriter {
    constructor({draft=false,follow=()=>false,scroll=()=>{}}={}){
      this.draft=draft;
      this.follow=follow;
      this.scroll=scroll;
      this.parts=[];
      this.tick=this.tick.bind(this);
    }
    cancel(){
      cancelAnimationFrame(this.frame);
      this.parts=[];
      this.done=null;
    }
    finish(){
      if(!this.parts.length)return;
      const follow=this.follow();
      for(const part of this.parts)this.complete(part);
      this.end();
      if(follow)this.scroll();
    }
    complete(part){
      part.el.textContent=part.text;
      part.el.classList.remove('writing','queuedText');
      if(this.draft)part.el.style.removeProperty('min-height');
    }
    end(){
      const done=this.done;
      this.cancel();
      done?.();
    }
    snapshot(el,text){
      if(!text||this.parts[0]?.text===text||!text.startsWith(el.textContent))return;
      const current=this.parts[0];
      if(current?.el===el&&text.startsWith(current.text)){
        current.chars=split(text);
        current.text=text;
        this.rate();
        return;
      }
      this.start([{el,text}],el.textContent);
    }
    start(entries,seed='',done=null){
      this.cancel();
      this.done=done;
      const animated=!immediate();
      // Reserve line heights in the draft so the pending list stays under the pointer.
      const heights=this.draft&&animated?entries.map(({el})=>el.offsetHeight):[];
      for(const [i,{el,text}] of entries.entries()){
        if(!animated||!text||(!i&&text===seed)){el.textContent=text;continue;}
        const shown=!i&&seed&&text.startsWith(seed)?seed:'';
        const chars=split(text);
        const index=split(shown).length;
        if(heights[i])el.style.minHeight=heights[i]+'px';
        el.textContent=shown;
        el.classList.add(this.parts.length?'queuedText':'writing');
        this.parts.push({el,text,chars,index});
      }
      if(!this.parts.length){this.end();return;}
      this.rate();
      this.previous=performance.now();
      this.credit=0;
      this.frame=requestAnimationFrame(this.tick);
    }
    rate(){
      const remaining=this.parts.reduce((sum,p)=>sum+p.chars.length-p.index,0);
      this.speed=this.draft?Math.min(340,Math.max(64,remaining/2.6)):Math.min(75,Math.max(34,remaining/2.5));
    }
    tick(now){
      if(!this.parts.length)return;
      if(immediate()){this.finish();return;}
      // A delayed frame must never flush the accumulated backlog in one burst.
      this.credit+=Math.min(40,Math.max(0,now-this.previous))*this.speed/1000;
      this.previous=now;
      const count=Math.min(this.draft?6:2,Math.floor(this.credit));
      if(count){
        this.credit%=1;
        const follow=this.follow();
        const part=this.parts[0];
        const next=part.index+count;
        if(next>=part.chars.length){
          this.complete(part);
          this.parts.shift();
          if(this.parts.length){
            this.parts[0].el.classList.replace('queuedText','writing');
          }else this.end();
        }else{
          part.el.textContent+=part.chars.slice(part.index,next).join('');
          part.index=next;
        }
        if(follow)this.scroll();
      }
      if(this.parts.length)this.frame=requestAnimationFrame(this.tick);
    }
  }
  window.StoryWriter=StoryWriter;
})();
