import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLExporter } from 'three/addons/exporters/STLExporter.js';
import { Expand, Layers3, Minus, Plus, RotateCcw, RotateCw } from 'lucide-react';
import { kindLabel, pinsFor, type Design } from '../lib/design';

const PIN = 2.54; // 핀 헤더 간격 mm
const mat = (color: string, metalness = .2, roughness = .6) => new THREE.MeshStandardMaterial({ color, metalness, roughness });
/** 상자 하나로 오는 부품을 알아볼 수 있게 꾸민다: 보드 = 칩 + 핀 헤더 두 줄 + USB, 모듈 = 칩 + 핀 한 줄, 전원 = 단자, 모터 = 축. */
function decorate(group: THREE.Group, kind: string | undefined, a: number, b: number, c: number) {
  const top = b / 2;
  const add = (geo: THREE.BufferGeometry, m: THREE.Material, x: number, y: number, z: number) => { const o = new THREE.Mesh(geo, m); o.position.set(x, y, z); o.castShadow = true; group.add(o); return o; };
  const longX = a >= c, L = Math.max(a, c), S = Math.min(a, c);
  const at = (u: number, v: number, y: number): [number, number, number] => longX ? [u, y, v] : [v, y, u];
  if (kind === 'board' || kind === 'module') {
    if (L < 8 || S < 6) return;
    const chip = Math.min(S * .38, 14);
    add(new THREE.BoxGeometry(chip, 1.2, chip), mat('#1d2126', .1, .5), ...at(kind === 'board' ? 0 : L * .1, 0, top + .6));
    const gold = mat('#d4af37', .8, .3), pinGeo = new THREE.BoxGeometry(.7, 6, .7), baseGeo = new THREE.BoxGeometry(2.4, 2.4, 2.4), black = mat('#22262b');
    const rows = kind === 'board' ? [-(S / 2 - 1.6), S / 2 - 1.6] : [0];
    const n = Math.max(3, Math.min(kind === 'board' ? 20 : 8, Math.floor((kind === 'board' ? L : S) * .8 / PIN)));
    for (const r of rows) for (let i = 0; i < n; i++) {
      const u = (i - (n - 1) / 2) * PIN;
      const [x, , z] = kind === 'board' ? at(u, r, 0) : at(-(L / 2 - 1.8), u, 0);
      add(baseGeo, black, x, top + 1.2, z); add(pinGeo, gold, x, top + 3, z);
    }
    if (kind === 'board') add(new THREE.BoxGeometry(longX ? 6 : 8, 3, longX ? 8 : 6), mat('#c7ccd1', .85, .25), ...at(L / 2 - 2, 0, top + 1.5));
  } else if (kind === 'battery') {
    const r = Math.min(S * .08, 3);
    add(new THREE.CylinderGeometry(r, r, 3, 16), mat('#c8413b'), ...at(L / 2 - S * .25, -S * .2, top + 1.5));
    add(new THREE.CylinderGeometry(r, r, 3, 16), mat('#22262b'), ...at(L / 2 - S * .25, S * .2, top + 1.5));
    add(new THREE.BoxGeometry(longX ? L * .5 : S * 1.01, b * .5, longX ? S * 1.01 : L * .5), mat('#f1efe8', 0, .9), 0, 0, 0);
  } else if (kind === 'motor') {
    const r = Math.min(S, b) * .08 + .8, len = Math.max(L * .25, 6);
    const shaft = add(new THREE.CylinderGeometry(r, r, len, 16), mat('#d8dde2', .9, .2), ...at(L / 2 + len / 2, 0, 0));
    if (longX) shaft.rotation.z = Math.PI / 2; else shaft.rotation.x = Math.PI / 2;
  }
}

export function buildModel(design: Design, exploded = false, hidden: string[] = []) {
  const model = new THREE.Group();
  const kinds = new Map(design.parts.map(p => [p.id, p.kind]));
  const decorated = new Set<string>(); // 같은 부품이 여러 상자면 가장 큰 상자 하나만 꾸민다
  const biggest = new Map<string, number>();
  for (const p of design.primitives) if (p.shape === 'box') { const v = p.size[0] * p.size[1] * p.size[2]; if (v > (biggest.get(p.partId) ?? 0)) biggest.set(p.partId, v); }
  for (const p of design.primitives) {
    if (hidden.includes(p.partId)) continue;
    const [a, b, c] = p.size;
    const geometry = p.shape === 'box' ? new THREE.BoxGeometry(a,b,c) : p.shape === 'sphere' ? new THREE.SphereGeometry(a,24,16) : new THREE.CylinderGeometry(a,c,b,40);
    const group = new THREE.Group();
    const material = new THREE.MeshStandardMaterial({color:p.color,roughness:0.65,metalness:0.2});
    const mesh = new THREE.Mesh(geometry,material);
    mesh.castShadow = true; mesh.receiveShadow = true;
    group.add(mesh);
    if (p.shape === 'wheel') {
      const hub = new THREE.Mesh(new THREE.CylinderGeometry(a*.53,a*.53,b+2,24),new THREE.MeshStandardMaterial({color:'#aeb8ba',metalness:.65,roughness:.35}));
      group.add(hub);
      for (const side of [-1,1]) {
        const center = new THREE.Mesh(new THREE.CylinderGeometry(a*.19,a*.19,3,16),new THREE.MeshStandardMaterial({color:'#65747e',metalness:.7,roughness:.4}));
        center.position.y = side*(b/2+2); group.add(center);
        for(let j=0;j<6;j++) {
          const bolt = new THREE.Mesh(new THREE.CylinderGeometry(1.3,1.3,3,6),new THREE.MeshStandardMaterial({color:'#414c58'}));
          bolt.position.set(Math.cos(j*Math.PI/3)*a*.36,side*(b/2+2),Math.sin(j*Math.PI/3)*a*.36);group.add(bolt);
        }
      }
      for(let j=0;j<26;j++) {
        const tread = new THREE.Mesh(new THREE.BoxGeometry(a*.15,b+1,3),new THREE.MeshStandardMaterial({color:'#414a53',roughness:.95}));
        const theta = j*Math.PI*2/26;
        tread.position.set(Math.sin(theta)*(a+1),0,Math.cos(theta)*(a+1));tread.rotation.y=theta; group.add(tread);
      }
    } else {
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry,25),new THREE.LineBasicMaterial({color:'#61717b',transparent:true,opacity:.18}));group.add(edges);
      if (p.shape === 'box' && !decorated.has(p.partId) && biggest.get(p.partId) === a * b * c) { decorated.add(p.partId); decorate(group, kinds.get(p.partId), a, b, c); }
    }
    group.position.fromArray(p.position);
    if (exploded) { group.position.x *= 1.28; group.position.z *= 1.5; group.position.y = 45 + p.position[1]*1.45; }
    if (p.rotation) group.rotation.set(...p.rotation);
    group.userData.partId=p.partId;group.traverse(x=>{x.userData.partId=p.partId;});
    model.add(group);
  }
  return model;
}

export function downloadSTL(design: Design) {
  const model = buildModel(design);model.updateMatrixWorld(true);
  const data = new STLExporter().parse(model,{binary:true});
  const url=URL.createObjectURL(new Blob([new Uint8Array(data.buffer as ArrayBuffer)],{type:'application/octet-stream'}));
  const a=document.createElement('a');a.href=url;a.download=`${design.title}-concept-mm.stl`;a.click();URL.revokeObjectURL(url);
  model.traverse(x=>{if(x instanceof THREE.Mesh){x.geometry.dispose();(x.material as THREE.Material).dispose();}});
}

export default function ModelViewer({design,selected,onSelect,hidden}:{design:Design;selected:string;onSelect:(id:string)=>void;hidden:string[]}) {
  const host=useRef<HTMLDivElement>(null);
  const actions=useRef<{reset:()=>void;zoom:(n:number)=>void;rotate:(n:number)=>void}>({reset:()=>{},zoom:()=>{},rotate:()=>{}});
  const highlight=useRef<(id:string)=>void>(()=>{});
  const select=useRef(onSelect);select.current=onSelect;
  const [exploded,setExploded]=useState(false);
  const [error,setError]=useState(false);
  const [hover,setHover]=useState<{id:string;x:number;y:number}|null>(null);
  useEffect(()=>{
    if(!host.current)return;
    const container=host.current;
    let renderer:THREE.WebGLRenderer;
    try{renderer=new THREE.WebGLRenderer({antialias:true,alpha:true});}catch{setError(true);return;}
    renderer.setPixelRatio(Math.min(window.devicePixelRatio,2));renderer.shadowMap.enabled=true;renderer.shadowMap.type=THREE.PCFSoftShadowMap;
    renderer.setClearColor('#f0f3f8',0);renderer.outputColorSpace=THREE.SRGBColorSpace;renderer.toneMapping=THREE.ACESFilmicToneMapping;
    container.appendChild(renderer.domElement);
    const scene=new THREE.Scene();
    scene.add(new THREE.HemisphereLight('#ffffff','#a0a9bc',3));
    const key=new THREE.DirectionalLight('#fff6e8',4);key.position.set(-220,550,230);key.castShadow=true;
    key.shadow.mapSize.set(2048,2048);Object.assign(key.shadow.camera,{left:-550,right:550,top:550,bottom:-550,near:1,far:1800});key.shadow.bias=-.0005;scene.add(key);
    const fill=new THREE.DirectionalLight('#b1ccff',2);fill.position.set(300,180,-300);scene.add(fill);
    const model=buildModel(design,exploded,hidden);scene.add(model);
    let sel='',hov='';
    const paint=()=>{model.children.forEach(group=>group.traverse(x=>{if(x instanceof THREE.Mesh){const m=x.material as THREE.MeshStandardMaterial;const id=group.userData.partId;m.emissive.set(id===sel?'#2c55d6':id===hov?'#f0b429':'#000000');m.emissiveIntensity=id===sel?.18:id===hov?.22:0;}}));renderer.render(scene,camera);};
    highlight.current=(id)=>{sel=id;paint();};
    const bounds=new THREE.Box3().setFromObject(model);const center=bounds.isEmpty()?new THREE.Vector3():bounds.getCenter(new THREE.Vector3());
    const extent=bounds.isEmpty()?300:Math.max(...bounds.getSize(new THREE.Vector3()).toArray(),60);
    const floor=new THREE.Mesh(new THREE.PlaneGeometry(5000,5000),new THREE.ShadowMaterial({opacity:.12}));floor.rotation.x=-Math.PI/2;floor.position.y=bounds.isEmpty()?0:bounds.min.y-2;floor.receiveShadow=true;scene.add(floor);
    const grid=new THREE.GridHelper(2000,80,'#b6c4d5','#d9e0e9');grid.position.y=floor.position.y-.3;(grid.material as THREE.Material).transparent=true;(grid.material as THREE.Material).opacity=.55;scene.add(grid);
    const camera=new THREE.PerspectiveCamera(34,1,1,12000);
    const controls=new OrbitControls(camera,renderer.domElement);controls.enableDamping=false;controls.minDistance=extent*.6;controls.maxDistance=extent*8;controls.maxPolarAngle=Math.PI*.49;controls.target.copy(center);
    const draw=()=>renderer.render(scene,camera);
    const reset=()=>{const aspect=container.clientWidth/Math.max(container.clientHeight,1);camera.position.copy(center).add(new THREE.Vector3(-extent*1.28,extent*.95,-extent*1.48).multiplyScalar(aspect<1?1.8:1.3));controls.target.copy(center);controls.update();draw();};
    actions.current={reset,zoom:(n)=>{camera.position.sub(controls.target).multiplyScalar(n).add(controls.target);controls.update();draw();},rotate:(n)=>{camera.position.sub(controls.target).applyAxisAngle(new THREE.Vector3(0,1,0),n).add(controls.target);controls.update();draw();}};
    const resize=()=>{const w=container.clientWidth,h=container.clientHeight;renderer.setSize(w,h);camera.aspect=w/h;camera.updateProjectionMatrix();draw();};
    const observer=new ResizeObserver(resize);observer.observe(container);reset();resize();controls.addEventListener('change',draw);
    let down={x:0,y:0};const pointerDown=(e:PointerEvent)=>{down={x:e.clientX,y:e.clientY};};
    const pointerUp=(e:PointerEvent)=>{if(Math.hypot(e.clientX-down.x,e.clientY-down.y)>5)return;const rect=renderer.domElement.getBoundingClientRect();const ray=new THREE.Raycaster();ray.setFromCamera(new THREE.Vector2((e.clientX-rect.left)/rect.width*2-1,-(e.clientY-rect.top)/rect.height*2+1),camera);const hit=ray.intersectObject(model,true).find(h=>h.object instanceof THREE.Mesh);if(hit)select.current(String(hit.object.userData.partId));};
    let frame=0;
    const pointerMove=(e:PointerEvent)=>{if(e.buttons||frame)return;frame=requestAnimationFrame(()=>{frame=0;const rect=renderer.domElement.getBoundingClientRect();const ray=new THREE.Raycaster();ray.setFromCamera(new THREE.Vector2((e.clientX-rect.left)/rect.width*2-1,-(e.clientY-rect.top)/rect.height*2+1),camera);const hit=ray.intersectObject(model,true).find(h=>h.object instanceof THREE.Mesh);const id=hit?String(hit.object.userData.partId):'';renderer.domElement.style.cursor=id?'pointer':'';if(id!==hov){hov=id;paint();}setHover(id?{id,x:e.clientX-rect.left,y:e.clientY-rect.top}:null);});};
    const pointerLeave=()=>{if(frame){cancelAnimationFrame(frame);frame=0;}if(hov){hov='';paint();}setHover(null);};
    renderer.domElement.addEventListener('pointerdown',pointerDown);renderer.domElement.addEventListener('pointerup',pointerUp);renderer.domElement.addEventListener('pointermove',pointerMove);renderer.domElement.addEventListener('pointerleave',pointerLeave);
    return()=>{observer.disconnect();controls.dispose();renderer.domElement.removeEventListener('pointerdown',pointerDown);renderer.domElement.removeEventListener('pointerup',pointerUp);renderer.domElement.removeEventListener('pointermove',pointerMove);renderer.domElement.removeEventListener('pointerleave',pointerLeave);if(frame)cancelAnimationFrame(frame);scene.traverse(x=>{if(x instanceof THREE.Mesh||x instanceof THREE.LineSegments){x.geometry.dispose();const materials=Array.isArray(x.material)?x.material:[x.material];materials.forEach(m=>m.dispose());}});renderer.dispose();renderer.domElement.remove();};
  },[design,exploded,hidden]);
  useEffect(()=>highlight.current(selected),[selected,design,exploded,hidden]);
  return <div className="model-stage">
    <div ref={host} className="model-canvas" role="img" aria-label={`${design.title}의 회전 가능한 3D 개념 모델. 아래 부품 목록에서도 구성 요소를 선택할 수 있어요.`}/>
    {hover&&<HoverCard design={design} id={hover.id} x={hover.x} y={hover.y}/>}
    {error&&<div className="model-fallback">이 브라우저에서 3D를 표시할 수 없어요.<br/>부품과 배선 탭은 계속 이용할 수 있어요.</div>}
    <div className="model-badge"><span/>3D 개념 모델 <span className="badge-separator"/>제작 검증 전</div>
    <div className="model-top-actions"><button title="시점 초기화" aria-label="시점 초기화" onClick={()=>actions.current.reset()}><RotateCcw size={16}/></button><button title="모델 전체 보기" aria-label="모델 전체 보기" onClick={()=>actions.current.reset()}><Expand size={16}/></button></div>
    <div className="model-bottom"><div className="viewport-toolbar"><button className={exploded?'active':''} onClick={()=>setExploded(!exploded)} aria-pressed={exploded}><Layers3 size={16}/><span>{exploded?'조립 뷰':'분해 뷰'}</span></button><i/><button aria-label="축소" onClick={()=>actions.current.zoom(1.15)}><Minus size={16}/></button><button aria-label="확대" onClick={()=>actions.current.zoom(.87)}><Plus size={16}/></button><i/><button aria-label="왼쪽으로 회전" title="왼쪽으로 회전" onClick={()=>actions.current.rotate(.25)}><RotateCcw size={15}/></button><button aria-label="오른쪽으로 회전" title="오른쪽으로 회전" onClick={()=>actions.current.rotate(-.25)}><RotateCw size={15}/></button></div><div className="axis-gizmo"><span className="axis-y">Y</span><span className="axis-z">Z</span><span className="axis-x">X</span><svg viewBox="0 0 70 70" aria-hidden="true"><path d="M35 39V9" stroke="#5f927b"/><path d="M35 39 10 52" stroke="#5f85cc"/><path d="m35 39 24 14" stroke="#cc796c"/><circle cx="35" cy="39" r="3" fill="#8997a8"/></svg></div></div>
    <p className="orbit-help">드래그로 회전 · 스크롤로 확대 · 마우스를 올리면 이름과 연결 핀 · 눌러서 선택</p>
  </div>;
}

const wireColor={power:'#ce645a',ground:'#65738a',signal:'#4b75cd'};
function HoverCard({design,id,x,y}:{design:Design;id:string;x:number;y:number}) {
  const part=design.parts.find(p=>p.id===id);
  if(!part)return null;
  const pins=pinsFor(design,id);
  return <div className="model-hover" style={{left:x+16,top:y+12}} role="tooltip">
    <b>{part.name}</b>
    <small>{part.kind?kindLabel[part.kind]:part.category}{part.quantity>1?` · ${part.quantity}개`:''}</small>
    {pins.length?<ul>{pins.slice(0,6).map((l,i)=><li key={i}><i style={{background:wireColor[l.kind]}}/><span className="pin">{l.pin}</span><span>→ {l.otherName} <em>{l.otherPin}</em></span></li>)}{pins.length>6&&<li className="more">+ {pins.length-6}개 더 (눌러서 전체 보기)</li>}</ul>:<p>전기 연결 없음</p>}
  </div>;
}
