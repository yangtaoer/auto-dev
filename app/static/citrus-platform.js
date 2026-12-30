/* The web rail and the Windows theme gallery share the Blender AD3D meshes.
 * Object transforms in this file use the rig's local Z-up coordinate system. */
import * as THREE from './vendor/three/three.module.js';
import {platformFor} from './theme-core.js?v=1.0-Beta.125';

const {sin, cos, PI} = Math;
const props = new Set([0, 7, 8, 9, 12, 13, 14, 15, 16]);
function smooth(x) {
  const t = Math.min(1, Math.max(0, x));
  return t*t*(3-2*t);
}

async function fetchScene(key, signal) {
  const url = new URL('./desktop-scenes/models/'+key+'.meshz',import.meta.url);
  const res = await fetch(url, {signal, credentials:'omit'});
  if (!res.ok) throw new Error('Scene '+res.status);
  const decoded = res.body.pipeThrough(new DecompressionStream('deflate'));
  return new Response(decoded).arrayBuffer();
}

// Batch the small copies of leaves, rings, stars, etc. into one draw per joint.
// As on Windows, the original fruit channels are replaced by the Citrus rig.
export function unpackPlatform(data) {
  const view = new DataView(data);
  if (data.byteLength > 8*1024*1024 || view.getUint32(0) !== 0x41443344 || view.getUint8(4)!==1)
    throw new Error('Invalid AD3D scene');
  let offset=5, nvert=0, nidx=0;
  const count = limit => {
    const n=view.getUint32(offset,true);
    offset+=4;
    if (!n || n>limit) throw new Error('Invalid AD3D count');
    return n;
  };
  const parts=new Map();
  for(let shape=count(256);shape>0;shape--){
    const vertices=count(65535), indices=count(1000000);
    const points=offset, faces=points+9*vertices;
    offset=faces+2*indices;
    for(let copy=count(512);copy>0;copy--){
      const start=offset, joint=view.getUint8(start);
      offset+=72;
      if(joint>=18) throw new Error('Invalid joint');
      if(!props.has(joint)) continue;
      nvert+=vertices;nidx+=indices;
      if(nvert>1000000 || nidx>5000000 || indices%3!==0) throw new Error('Invalid geometry');
      const matrix=new THREE.Matrix4().fromArray(Array.from({length:16},(_,i)=>view.getFloat32(start+8+4*i,true)));
      if(!matrix.elements.every(Number.isFinite) || !matrix.determinant()) throw new Error('Invalid transform');
      if(!parts.has(joint)) parts.set(joint,{nv:0,ni:0,copies:[]});
      const part=parts.get(joint);
      part.nv+=vertices;part.ni+=indices;
      part.copies.push({start,matrix,points,faces,vertices,indices});
    }
  }
  if(offset!==data.byteLength || ![0,7,8,12,13,14,15].every(id=>parts.has(id))) throw new Error('Incomplete scene');
  const geometries=new Map();
  const point=new THREE.Vector3(),normal=new THREE.Vector3();
  for(const [joint,{nv,ni,copies}] of parts){
    const pos=new Float32Array(nv*3), norm=new Float32Array(nv*3);
    const color=new Uint8Array(nv*3), finish=new Uint8Array(nv*3);
    const index=nv>65535 ? new Uint32Array(ni) : new Uint16Array(ni);
    let base=0,k=0;
    for(const {start,matrix,points,faces,vertices,indices} of copies){
      const nm=new THREE.Matrix3().getNormalMatrix(matrix);
      const pigment=new Uint8Array(data,start+2,3), surface=new Uint8Array(data,start+5,3);
      for(let i=0;i<vertices;i++){
        const p=points+i*9,j=(base+i)*3;
        point.set(view.getInt16(p,true),view.getInt16(p+2,true),view.getInt16(p+4,true))
          .multiplyScalar(1/8192).applyMatrix4(matrix).toArray(pos,j);
        normal.set(view.getInt8(p+6),view.getInt8(p+7),view.getInt8(p+8)).applyNormalMatrix(nm).toArray(norm,j);
        color.set(pigment,j);finish.set(surface,j);
      }
      for(let i=0;i<indices;i++){
        const v=view.getUint16(faces+i*2,true);
        if(v>=vertices) throw new Error('Invalid index');
        index[k++]=base+v;
      }
      base+=vertices;
    }
    const geometry=new THREE.BufferGeometry();
    geometry.setAttribute('position',new THREE.BufferAttribute(pos,3));
    geometry.setAttribute('normal',new THREE.BufferAttribute(norm,3));
    geometry.setAttribute('paint',new THREE.BufferAttribute(color,3,true));
    geometry.setAttribute('finish',new THREE.BufferAttribute(finish,3,true));
    geometry.setIndex(new THREE.BufferAttribute(index,1));
    geometries.set(joint,geometry);
  }
  return geometries;
}

function enamel() {
  return new THREE.ShaderMaterial({
    side:THREE.DoubleSide, uniforms:{time:{value:0}},
    vertexShader:`
      attribute vec3 paint,finish;
      varying vec3 paintColor,materialProps,worldNormal,worldPos;
      void main(){
        paintColor=paint; materialProps=finish;
        worldNormal=mat3(modelMatrix)*normal;
        vec4 p=modelMatrix*vec4(position,1.);
        worldPos=p.xyz;
        gl_Position=projectionMatrix*viewMatrix*p;
      }`,
    fragmentShader:`
      varying vec3 paintColor,materialProps,worldNormal,worldPos;
      uniform float time;
      void main(){
        vec3 n=normalize(worldNormal),v=normalize(cameraPosition-worldPos);
        vec3 l=normalize(vec3(-3.7,7.,4.6)), h=normalize(v+l);
        float rim=pow(1.-clamp(dot(n,v),0.,1.),2.8);
        vec3 env=mix(vec3(.66,.39,.21),vec3(.49,.78,1.),n.y*.5+.5);
        vec3 light=env*.54+vec3(1.03,.98,.91)*(.14+.95*max(0.,dot(n,l)));
        vec3 reflected=reflect(-v,n);
        float softbox=smoothstep(.65,1.,reflected.y)*(.59+.29*cos(reflected.z*6.-time));
        float gloss=pow(max(0.,dot(h,n)),mix(152.,14.,materialProps.y));
        vec3 shine=mix(vec3(.93,.99,1.),paintColor,materialProps.x)*
          (gloss*(.86-.72*materialProps.y)+(.08+.53*materialProps.x)*softbox);
        vec3 edge=mix(vec3(1.,.75,.41),vec3(.33,.98,1.),smoothstep(-1.,1.,n.x));
        float pulse=1.05+.35*sin(atan(-worldPos.z,worldPos.x)*5.-time*4.+worldPos.y*2.);
        vec3 c=paintColor*paintColor*light+shine+rim*edge*.37+paintColor*materialProps.z*pulse;
        gl_FragColor=vec4(sqrt(max(c/(1.+.22*c),vec3(0.))),1.);
      }`,
  });
}

export class CitrusPlatform {
  constructor(host, load=fetchScene) {
    this.host=host;
    this.load=load;
    this.time=0;
    this.gesture=0;
    this.started=-10;
    this.material=enamel();
    this.group=new THREE.Group();
    this.group.rotation.x=-PI/2;
    host.scene.add(this.group);
    host.groundY=.61;
    host.buildContactShadow();
    host.contactShadow.scale.setScalar(.72);
    host.camera=new THREE.OrthographicCamera(-2,2,2,-2,.1,30);
    host.ambientLight.intensity=1.65;
    host.keyLight.intensity=2.25;
    const fill=new THREE.DirectionalLight(0xfff6eb,1.07);
    fill.position.set(3.4,.8,3.6);
    host.scene.add(fill);
  }

  clear() {
    this.request?.abort();
    this.group.traverse(o=>o.geometry?.dispose());
    this.group.clear();
    this.joints=null;
  }

  switchTo(theme) {
    const host=this.host,key=platformFor(theme).key;
    if(this.key===key && this.request && !this.request.signal.aborted) return this.pending;
    this.clear();
    this.key=key;
    host.root.dataset.platform=key;
    host.root.dataset.renderer='sprite';
    host.root.classList.remove('is-scene');
    host.presented=false;
    const request=this.request=new AbortController();
    this.pending=this.loadPlatform(key,request.signal);
    return this.pending;
  }

  async loadPlatform(key,signal) {
    const host=this.host;
    try {
      const data=await this.load(key,signal);
      if(signal.aborted || host.disposed) return;
      const joints=this.joints=new Map();
      for(const [id,geometry] of unpackPlatform(data)){
        const mesh=new THREE.Mesh(geometry,this.material);
        mesh.name='stage-'+id;
        this.group.add(mesh);
        joints.set(id,mesh);
      }
      // Restore the same parented prop pivots as desktop/src/stage/rig.rs.
      for(const [id,parent,x,y,z] of [[9,8,-1.23,.11,1.856],[13,12,-.358,0,.033],
              [14,12,.358,0,.033],[16,8,1.29,-.1,1.81]]){
        const part=joints.get(id);
        if(!part) continue;
        part.geometry.translate(-x,-y,-z);
        part.position.set(x,y,z);
        joints.get(parent).add(part);
      }
      host.invalidate();
    } catch (e) {
      if(signal.aborted) return;
      this.clear();
      console.warn('Using the matching wallpaper animation',e);
    }
  }

  resize(aspect) {
    const size=Math.max(2.04,2.04/aspect);
    Object.assign(this.host.camera,{left:-size*aspect,right:size*aspect,top:size,bottom:-size});
    this.host.camera.updateProjectionMatrix();
  }

  play(gesture) {
    if(!this.joints) return false;
    this.gesture=gesture;
    this.started=this.time;
    this.host.companion.play(gesture===4?'Hello':gesture===5?'Curious':'Idle');
    return true;
  }

  draw(delta) {
    if(!this.joints) return;
    const {orb,camera,ball,companion,gaze,contactShadow}=this.host;
    const strength=orb.reducedMotion ? 0 : orb.appearanceMotion==='reduced' ? .2 : 1;
    const last=this.time;
    this.time+=delta*.001*(strength===1?1:strength*.6);
    const t=strength?this.time:0, age=strength?this.time-this.started:10;
    const a=this.gesture, energy=smooth(age*7)*(1-smooth((age-1.35)*1.35))*strength;
    const spin=a===1 && strength===1?2*PI*smooth((age-.12)/1.28):0;
    const dance=a===2?energy:0,fly=a===3?energy:0;
    const step=sin(age*9), busy=this.host.mode()==='working';
    const beat=busy?3.8:2.55;
    const jump=strength*Math.max(0,sin(t*beat))**2*(busy ? .205 : .12)+(.33+.095*step)*energy;
    const squash=1+.043*sin(t*beat-.32)*strength+.04*energy*step;
    const scale=.795/.95;
    const follow=orb.pointer.near?strength:0;
    const k=strength?1-Math.exp(-delta/125):1;
    gaze.x+=(follow*orb.pointer.targetX-gaze.x)*k;
    gaze.y+=(follow*orb.pointer.targetY-gaze.y)*k;
    ball.position.set(.079*sin(t*beat*.5)+.18*step*dance,.61+scale*squash+jump,.13);
    ball.scale.set(scale/Math.sqrt(squash),scale*squash,scale/Math.sqrt(squash));
    ball.rotation.set(.08*sin(t*1.97)-.18*gaze.y,.29*sin(t*1.45)+.22*gaze.x+spin,
      -.115*sin(t*beat*.5)-.23*step*dance,'YXZ');
    if(strength===1 && age>3 && last%8.5<6 && t%8.5>=6) companion.play('Hello');
    companion.animate(null,t,strength,delta);
    contactShadow.position.x=ball.position.x;
    contactShadow.position.z=ball.position.z;
    contactShadow.material.opacity=.54-jump*.55;
    this.material.uniforms.time.value=t;
    const j=this.joints;
    j.get(7).rotation.z=.43*t+spin;
    const orbit=.53*sin(t*1.43)+spin;
    j.get(8).rotation.set(-.095*sin(t*2.36),0,orbit,'ZXY');
    j.get(8).position.set(.26*sin(orbit),.26*(1-cos(orbit)),.133*sin(t*2.71));
    if(j.has(9)) j.get(9).rotation.y=t*4;
    const flight=t*1.06+1.02+spin, x=1.22*sin(flight);
    j.get(12).position.set(x,.89+.35*cos(flight),2.30+.145*sin(t*3.91)+.15*cos(flight)-.26*fly+.07*energy);
    j.get(12).rotation.set(-.12+.11*sin(t*2),.19*cos(flight)+.12*sin(t*6),-x*.26+.20*sin(t*3.03),'ZYX');
    j.get(13).rotation.z=-t*21;
    j.get(14).rotation.z=t*21;
    j.get(15).rotation.z=-t*.49+spin;
    if(j.has(16))j.get(16).rotation.set(.3*sin(t*1.46),0,t*1.84,'ZYX');
    camera.position.set(.60*sin(t*1.05),4.4,9.4);
    camera.lookAt(0,1.41+energy*.12,0);
    this.host.present();
  }

  dispose() {
    this.clear();
    this.group.removeFromParent();
    this.material.dispose();
  }
}
