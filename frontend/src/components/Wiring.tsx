import { useState } from 'react';
import { AlertTriangle, Cable } from 'lucide-react';
import type { Design } from '../lib/design';

const colors={power:'#ce645a',ground:'#65738a',signal:'#4b75cd'};
export default function Wiring({design}:{design:Design}) {
  const [active,setActive]=useState<number|null>(null);
  const ids=[...new Set(design.connections.flatMap(c=>[c.from,c.to]))];
  const name=(id:string)=>design.parts.find(p=>p.id===id)?.name??id;
  return <div className="wiring-page"><div className="section-intro"><div><h3>연결 관계를 한눈에</h3><p>선택한 연결의 단자와 주의 사항을 확인해 보세요.</p></div><Cable size={24}/></div>
    <div className="wiring-diagram"><svg viewBox={`0 0 800 ${Math.max(360,Math.ceil(ids.length/2)*135+30)}`} role="img" aria-label="부품 사이의 연결 관계 개념도">
      {design.connections.map((c,i)=>{const a=ids.indexOf(c.from),b=ids.indexOf(c.to);const ax=a%2?570:230,ay=75+Math.floor(a/2)*135,bx=b%2?570:230,by=75+Math.floor(b/2)*135;return <path key={i} d={`M${ax},${ay} C${400+i*9},${ay} ${400+i*9},${by} ${bx},${by}`} fill="none" stroke={colors[c.kind]} strokeWidth={active===i?4:2} opacity={active===null||active===i?1:.15} strokeDasharray={c.kind==='signal'?'6 4':undefined}/>;})}
      {ids.map((id,i)=><g key={id} transform={`translate(${i%2?570:30},${30+Math.floor(i/2)*135})`}><rect width="200" height="90" rx="8" fill="white" stroke="#cad5e3"/><rect x="13" y="17" width="6" height="56" rx="3" fill="#5375c7"/><text x="30" y="40" fill="#28384d" fontSize="13" fontWeight="600">{name(id).slice(0,16)}</text><text x="30" y="65" fill="#65738a" fontSize="11">{id}</text></g>)}
    </svg><div className="wire-legend">{Object.entries(colors).map(([kind,color])=><span key={kind}><i style={{background:color}}/>{kind==='power'?'전원':kind==='ground'?'접지':'신호·제어'}</span>)}</div></div>
    <div className="safety-note"><AlertTriangle size={17}/><span>개념 연결도예요. 정확한 핀 번호·전압·전류와 공통 접지 조건은 부품 데이터시트로 검증한 뒤 연결해 주세요.</span></div>
    <div className="connection-list">{design.connections.map((c,i)=><button key={i} className={active===i?'selected':''} onClick={()=>setActive(active===i?null:i)}><i style={{background:colors[c.kind]}}/><div><b>{name(c.from)} <span>{c.fromPin}</span> → {name(c.to)} <span>{c.toPin}</span></b><p>{c.note}</p></div></button>)}{!design.connections.length&&<p>이 설계에는 전기 연결이 없어요.</p>}</div>
  </div>;
}
