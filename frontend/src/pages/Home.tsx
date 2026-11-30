import { lazy, Suspense, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { AlertTriangle, ArrowDownToLine, ArrowRight, BookOpen, Box, Cable, Check, CheckCircle2, ChevronDown, ChevronRight, CircleHelp, Clock3, Component, ExternalLink, Eye, EyeOff, FolderOpen, History, LoaderCircle, Maximize2, MessageSquare, Plus, Search, Settings2, ShieldCheck, Sparkles, X } from 'lucide-react';
import { kindLabel, pinsFor, sample, type Design, type Part, type Project } from '../lib/design';
import Wiring from '../components/Wiring';
import ChatPanel from '../components/ChatPanel';
import '../workbench.css';

const ModelViewer=lazy(()=>import('../components/ModelViewer'));
const tabs=[{id:'model',name:'3D 모델',icon:Box},{id:'parts',name:'부품 목록',icon:Component},{id:'wiring',name:'배선 가이드',icon:Cable},{id:'steps',name:'제작 순서',icon:BookOpen}];
const suggestions=['화성 탐사 로버','책상을 정리하는 로봇 팔','자동으로 물을 주는 화분'];
const fallbackError='요청을 완료하지 못했어요. 입력한 내용은 그대로예요. 잠시 후 다시 시도해 주세요.';
type Saved={id:string;title:string;created_at:string};

function download(name:string,data:string,type='application/json'){
  const url=URL.createObjectURL(new Blob([data],{type}));const a=document.createElement('a');a.href=url;a.download=name;a.click();URL.revokeObjectURL(url);
}

function Modal({title,children,onClose}:{title:string;children:ReactNode;onClose:()=>void}) {
  const ref=useRef<HTMLDialogElement>(null);
  useEffect(()=>{ref.current?.showModal();},[]);
  return <dialog ref={ref} className="fl-modal" onCancel={onClose} onClick={e=>{if(e.target===e.currentTarget)onClose();}}><div className="modal-heading"><h2>{title}</h2><button className="icon-btn" aria-label="닫기" onClick={onClose}><X size={20}/></button></div>{children}</dialog>;
}

function SourceLinks({part}:{part:Part}) {
  return <div className="source-links">{part.sources?.length?part.sources.map((source,i)=><a key={source.url} href={source.url} target="_blank" rel="noopener noreferrer"><ExternalLink size={13}/><span>{source.title||`판매처 후보 ${i+1}`}</span></a>):<a href={`https://www.google.com/search?q=${encodeURIComponent(`${part.query||part.name} buy`)}`} target="_blank" rel="noopener noreferrer"><Search size={13}/>부품 검색</a>}<small>{part.sources?.length?'검색·참고 링크 · 규격·재고 확인 필요':'아직 확인된 판매 페이지가 없어요.'}</small></div>;
}

export default function Home() {
  const [design,setDesign]=useState<Design>(sample);
  const [project,setProject]=useState<Project|null>(null);
  const [tab,setTab]=useState('model');
  const [selected,setSelected]=useState('chassis');
  const [hidden,setHidden]=useState<string[]>([]);
  const [prompt,setPrompt]=useState('');
  const [busy,setBusy]=useState(false);
  const [status,setStatus]=useState('');
  const [preview,setPreview]=useState('');
  const [error,setError]=useState('');
  const [notice,setNotice]=useState('');
  const [budget,setBudget]=useState('20만~40만원');
  const [modal,setModal]=useState<'history'|'settings'|'help'|null>(null);
  const [saved,setSaved]=useState<Saved[]>([]);
  const [historyError,setHistoryError]=useState('');
  const [exportOpen,setExportOpen]=useState(false);
  const [filter,setFilter]=useState('전체');
  const [query,setQuery]=useState('');
  const [askRef,setAskRef]=useState<string|null>(null);
  const input=useRef<HTMLTextAreaElement>(null);
  const form=useRef<HTMLFormElement>(null);
  const part=design.parts.find(p=>p.id===selected)??design.parts[0];
  const categories=['전체',...new Set(design.parts.map(p=>p.category))];
  const shown=design.parts.filter(p=>(filter==='전체'||p.category===filter)&&`${p.name} ${p.spec}`.toLowerCase().includes(query.toLowerCase()));

  function apply(p:Project){setProject(p);setDesign(p.design);setSelected(p.design.parts[0]?.id??'');setHidden([]);setTab('model');setFilter('전체');setQuery('');localStorage.setItem('formlab_last',p.id);}
  async function loadProject(id:string){
    const response=await fetch(`/api/designs/projects/${encodeURIComponent(id)}`);const body=await response.json();if(!response.ok)throw new Error(body.error||fallbackError);apply(body.project);
  }
  useEffect(()=>{const id=localStorage.getItem('formlab_last');if(id)void loadProject(id).catch(()=>{setNotice('이전에 저장한 설계를 불러오지 못했어요. 예시를 보여 드려요.');});},[]);
  useEffect(()=>{if(!notice)return;const id=window.setTimeout(()=>setNotice(''),6000);return()=>window.clearTimeout(id);},[notice]);
  async function openHistory(){setModal('history');setHistoryError('');try{const r=await fetch('/api/designs/projects');if(!r.ok)throw new Error();const body=await r.json();setSaved(body.projects);}catch{setHistoryError('저장한 설계를 불러오지 못했어요. 다시 열어 주세요.');}}
  function newProject(){if(busy)return;setProject(null);setDesign(sample);setSelected('chassis');setHidden([]);setPrompt('');setError('');setPreview('');setTab('model');localStorage.removeItem('formlab_last');setNotice('새 아이디어를 적어 주세요. 현재 모델은 로버 예시예요.');input.current?.focus();}
  function focusPrompt(){form.current?.scrollIntoView({behavior:'smooth',block:'center'});input.current?.focus();}
  async function generate(e:FormEvent){
    e.preventDefault();if(busy)return;if(prompt.trim().length<5){setError('만들고 싶은 것을 5자 이상 적어 주세요.');input.current?.focus();return;}
    setBusy(true);setError('');setPreview('');setStatus('설계 요청을 보내고 있어요.');
    try{
      const response=await fetch('/api/designs/generate',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({prompt:prompt.trim(),budget})});
      if(!response.ok){const body=await response.json();throw new Error(body.error||fallbackError);}
      if(!response.body)throw new Error(fallbackError);
      const reader=response.body.getReader(),decoder=new TextDecoder();let pending='',completed=false;
      const consume=(line:string)=>{if(!line.trim())return;const event=JSON.parse(line);if(event.type==='error')throw new Error(event.message);if(event.type==='status')setStatus(event.message);if(event.type==='preview')setPreview(event.message);if(event.type==='done'){apply(event.project);completed=true;setNotice('설계를 저장했어요. 3D·부품·배선을 확인해 보세요.');}};
      for(;;){const{done,value}=await reader.read();if(done)break;pending+=decoder.decode(value,{stream:true});const lines=pending.split('\n');pending=lines.pop()??'';lines.forEach(consume);}if(pending.trim())consume(pending);if(!completed)throw new Error(fallbackError);
    }catch(err){setError(err instanceof Error?err.message:fallbackError);}finally{setBusy(false);setStatus('');}
  }
  async function exportSTL(){setExportOpen(false);try{const{downloadSTL}=await import('../components/ModelViewer');downloadSTL(design);setNotice('mm 단위 개념 모델을 내려받았어요. 출력 전 수정·검증이 필요해요.');}catch{setNotice('3D 파일을 만들지 못했어요. 다시 시도해 주세요.');}}
  function exportCSV(){const cell=(s:string|number)=>`"${String(s).replace(/^[=+@\-]/,"'$&").replace(/"/g,'""')}"`;const rows=[['부품','수량','분류','제안 규격','참고 링크'],...design.parts.map(p=>[p.name,p.quantity,p.category,p.spec,p.sources?.map(s=>s.url).join(' ')??'판매처 확인 필요'])];download(`${design.title}-부품목록.csv`,'\uFEFF'+rows.map(r=>r.map(cell).join(',')).join('\r\n'),'text/csv;charset=utf-8');setExportOpen(false);}
  return <main className="formlab-app">
    <a className="skip-link" href="#workspace">설계 화면으로 건너뛰기</a>
    <header className="topbar"><div className="brand-group"><a href="/" className="brand" aria-label="Formlab 홈"><span className="brand-mark"><Box size={22} strokeWidth={1.7}/></span>formlab<span className="brand-period">.</span></a><span className="top-divider"/><button className="workspace-name" onClick={()=>void openHistory()}><FolderOpen size={15}/>나의 작업 공간<ChevronDown size={13}/></button><span className="preview-pill">미리보기</span></div><div className="top-actions"><span className="save-state"><span/>{project?'저장됨':'예시 프로젝트'}</span><div className="export-wrap"><button className="quiet-button export-button" onClick={()=>setExportOpen(!exportOpen)} aria-expanded={exportOpen}><ArrowDownToLine size={15}/><span>내보내기</span><ChevronDown size={12}/></button>{exportOpen&&<><button className="popover-dismiss" aria-label="내보내기 메뉴 닫기" onClick={()=>setExportOpen(false)}/><div className="export-menu"><button onClick={()=>void exportSTL()}>3D 개념 모델 (.stl)</button><button onClick={exportCSV}>부품 목록 (.csv)</button><button onClick={()=>{download(`${design.title}-설계.json`,JSON.stringify({kind:'unverified-concept',units:'mm',...design},null,2));setExportOpen(false);}}>전체 설계 (.json)</button><p>개념 모델이며 가공 도면이 아니에요.</p></div></>}</div><button className="avatar" onClick={()=>setModal('help')} aria-label="이용 안내">나</button><button className="mobile-create icon-btn" aria-label="아이디어 입력하기" onClick={focusPrompt}><Sparkles size={19}/></button></div></header>
    <div className="app-layout">
      <aside className="assistant-panel"><div className="assistant-title"><span><MessageSquare size={15}/>설계 어시스턴트</span><button className="icon-btn" title="새 설계" aria-label="새 설계" onClick={newProject} disabled={busy}><Plus size={18}/></button></div><div className="conversation">
        <div className="assistant-welcome"><span className="assistant-symbol"><Sparkles size={21} strokeWidth={1.6}/></span><h1>상상을,<br/>만들 수 있게.</h1><p>머릿속 아이디어를 꺼내 주세요.<br/>함께 첫 번째 설계를 만들어 봐요.</p></div>
        <div className="message-user"><span>{project?'나의 아이디어':'예시 아이디어'}</span><p>{project?.prompt??'나는 화성 탐사를 하는 로버를 만들고 싶어.'}</p></div>
        <div className="message-assistant"><div className="assistant-message-label"><span className="mini-symbol"><Sparkles size={12}/></span>Formlab<span>AI</span></div><h2>{project?'아이디어를 설계로 옮겼어요.':'좋아요, 탐험을 시작해 볼까요?'}</h2><p>{busy?(preview||'요청에 맞는 부품과 형태를 설계하고 있어요. 잠시만 기다려 주세요.'):design.summary}</p>{!busy&&<AiNotice ai={design.ai}/>}{!busy&&<div className="deliverable-list"><span><Check size={13}/>입체적인 구조와 부품 배치</span><span><Check size={13}/>필요한 부품과 구매처 후보</span><span><Check size={13}/>연결 관계와 제작 순서</span></div>}{!project&&!busy&&<div className="example-note">지상 실험용 로버 예시예요.<br/>새 아이디어를 입력하면 별도로 설계해요.</div>}</div>
        {project&&!busy&&<ChatPanel projectId={project.id} askRef={askRef} askName={design.parts.find(p=>p.id===askRef)?.name} onAsked={()=>setAskRef(null)} onApplied={apply}/>}
      </div><div className="prompt-area">
        <div className="suggestion-label">다른 아이디어로 시작하기</div>
        <div className="suggestions">{suggestions.map((s,i)=><button key={s} disabled={busy} onClick={()=>{setPrompt(`나는 ${s}${i===2?'을':'를'} 만들고 싶어. 지상 실험용으로 설계해 줘.`);input.current?.focus();}}>{i===0?<Box size={12}/>:i===1?<Settings2 size={12}/>:<Sparkles size={12}/>}<span>{s}</span><ArrowRight size={12}/></button>)}</div>
        <form ref={form} onSubmit={generate} className={`prompt-box${busy?' generating':''}`}>
          <label className="sr-only" htmlFor="design-prompt">만들고 싶은 것</label>
          <textarea ref={input} id="design-prompt" name="prompt" autoComplete="off" placeholder={'어떤 것을 만들고 싶나요?\n목적, 크기, 원하는 기능을 알려 주세요…'} maxLength={2000} value={prompt} onChange={e=>setPrompt(e.target.value)} onKeyDown={e=>{if((e.ctrlKey||e.metaKey)&&e.key==='Enter')form.current?.requestSubmit();}} rows={3} disabled={busy} aria-describedby={error?'prompt-error':undefined}/>
          <div className="prompt-tools"><button type="button" onClick={()=>setModal('settings')} title="제작 조건" aria-label="제작 조건 설정"><Settings2 size={14}/><span>{budget}</span></button><button className="send-button" type="submit" disabled={busy} aria-label="설계 생성하기">{busy?<LoaderCircle size={16} className="spin"/>:<ArrowRight size={18}/>}</button></div>
        </form>
        {busy&&<div className="generation-status" role="status"><LoaderCircle size={14} className="spin"/><span>{status}</span></div>}
        {error&&<p id="prompt-error" className="form-error" role="alert">{error}</p>}
        <p className="ai-disclaimer"><ShieldCheck size={12}/>AI가 만든 초안이에요. 제작 전 검증이 필요해요.</p>
        <button className="history-button" onClick={()=>void openHistory()} disabled={busy}><History size={14}/>저장한 설계<span>이 브라우저에서 계속하기<ChevronRight size={12}/></span></button>
      </div></aside>
      <section id="workspace" className="workspace"><div className="project-heading"><div><div className="project-breadcrumb">내 프로젝트<ChevronRight size={12}/><span>{project?'생성한 설계':'로버 예시'}</span></div><div className="project-title"><h2>{design.title}</h2><span className="draft-label">{project?(design.ai&&!design.ai.used?'규칙 기반 설계 초안':'AI 설계 초안'):'예시 설계'}</span></div><p>아이디어에서 첫 번째 프로토타입까지.</p></div><button className="quiet-button project-settings" onClick={()=>setModal('settings')}><Settings2 size={14}/><span>제작 조건</span></button></div>
        {project&&<div className="workspace-ai-notice"><AiNotice ai={design.ai}/></div>}
        <nav className="workspace-tabs" aria-label="설계 보기">{tabs.map(t=><button key={t.id} className={tab===t.id?'active':''} onClick={()=>setTab(t.id)} aria-current={tab===t.id?'page':undefined}><t.icon size={16}/><span>{t.name}</span>{t.id==='parts'&&<small>{design.parts.length}</small>}</button>)}</nav>
        {tab==='model'?<div className="model-workspace"><div className="viewport-column"><div className="viewport-heading"><span><Box size={14}/>조립 모델</span><span>투시 뷰<ChevronDown size={11}/></span></div><Suspense fallback={<div className="model-loading"><LoaderCircle className="spin" size={23}/><span>3D 작업 공간을 준비하고 있어요.</span></div>}><ModelViewer design={design} selected={selected} onSelect={setSelected} hidden={hidden}/></Suspense><div className="model-caption"><Maximize2 size={13}/><span>{design.dimensions}</span><span>단위: mm</span></div><div className="design-overview"><div><span>설계 구성</span><b>{design.parts.length}<small>종 부품</small></b></div><div><span>제작 난이도</span><b>{design.difficulty}</b></div><div><span>구매 비용</span><b>견적 필요<small>판매처에서 확인</small></b></div><div className="overview-visual"><Box size={35} strokeWidth={.8}/></div></div><div className="model-notice"><ShieldCheck size={15}/><p>지금은 가능성을 탐색하는 단계예요. 실제 부품 치수와 배선은 제작 전 확인해 주세요.</p></div></div>
          <aside className="parts-inspector"><div className="inspector-heading"><span><LayersIcon/>구성 요소</span><small>{design.parts.length}</small></div><div className="component-tree"><div className="tree-root"><ChevronDown size={13}/><Box size={15}/><span>{design.title}</span></div>{design.parts.map(p=><div key={p.id} className={`tree-part${selected===p.id?' selected':''}`}><button className="part-select" onClick={()=>setSelected(p.id)}><span className={`part-color category-${p.category}`}/><span>{p.name}</span><small>×{p.quantity}</small></button><button className="visibility-button" aria-label={`${p.name} ${hidden.includes(p.id)?'표시':'숨기기'}`} onClick={()=>setHidden(hidden.includes(p.id)?hidden.filter(id=>id!==p.id):[...hidden,p.id])}>{hidden.includes(p.id)?<EyeOff size={13}/>:<Eye size={13}/>}</button></div>)}</div><div className="part-detail"><div className="detail-label">선택한 구성 요소</div><div className="selected-part-symbol"><Component size={30} strokeWidth={1.1}/></div><h3>{part.name}</h3><div className="part-detail-meta"><span>{part.kind?kindLabel[part.kind]:part.category}</span><span>수량 {part.quantity}개</span></div><p>{part.spec}</p><PinList design={design} id={part.id} onSelect={setSelected}/><SourceLinks part={part}/>{project&&<button className="ask-about" onClick={()=>setAskRef(part.id)}><MessageSquare size={13}/>이것에 대해 묻기</button>}</div><button className="view-all-parts" onClick={()=>setTab('parts')}>전체 부품 목록 보기<ArrowRight size={14}/></button><div className="inspector-foot"><span/>외형 배치 모델 · 공차 미반영</div></aside>
        </div>:<div className="workspace-content">{tab==='parts'&&<><div className="section-intro"><div><h3>만들기 위해 필요한 것들</h3><p>제안 부품 {design.parts.length}종이에요. 구매 전 규격과 수량을 검토해 주세요.</p></div><button className="quiet-button" onClick={exportCSV}><ArrowDownToLine size={14}/><span>목록 저장</span></button></div><div className="parts-filters"><div className="filter-tabs">{categories.map(c=><button key={c} className={filter===c?'active':''} onClick={()=>setFilter(c)}>{c}</button>)}</div><label className="parts-search"><Search size={15}/><span className="sr-only">부품 검색</span><input placeholder="부품 검색" value={query} onChange={e=>setQuery(e.target.value)}/></label></div><div className="parts-table"><div className="parts-table-head"><span>부품 / 제안 규격</span><span>수량</span><span>구매처·참고 자료</span></div>{shown.map((p,i)=><div className="bom-row" key={p.id}><div className="bom-name"><span className="bom-number">{String(i+1).padStart(2,'0')}</span><div><h4>{p.name}<small>{p.category}</small>{p.aiProposed&&<small className="ai-badge">AI 제안 · 미검증</small>}{p.unlisted&&<small className="ai-badge">직접 골라 주세요</small>}</h4><p>{p.spec}</p>{p.why&&<p className="bom-why">이유: {p.why}</p>}</div></div><span className="bom-quantity">{p.quantity}<small>개</small></span><SourceLinks part={p}/></div>)}{!shown.length&&<p className="empty-state">조건에 맞는 부품이 없어요. 다른 이름으로 검색해 주세요.</p>}</div><div className="safety-note"><AlertTriangle size={17}/><span>검색 결과는 구매처 후보예요. 정확한 상품 일치·호환성·가격·배송·재고는 보장하지 않아요. 모든 필수 부품이 포함되었는지도 검토해 주세요.</span></div></>}{tab==='wiring'&&<Wiring key={project?.id??'sample'} design={design}/>}{tab==='steps'&&<><div className="section-intro"><div><h3>작은 검증부터, 한 단계씩.</h3><p>부품 구매와 조립에 앞서 설계의 전제를 확인해 주세요.</p></div><BookOpen size={25}/></div><div className="assumptions"><h4>이 설계의 전제</h4>{design.assumptions.map((a,i)=><p key={i}><CheckCircle2 size={15}/>{a}</p>)}</div><ol className="build-steps">{design.steps.map((s,i)=><li key={i}><span>{i+1}</span><div><h4>{s.title}</h4><p>{s.detail}</p></div></li>)}</ol><div className="warning-list"><h4><AlertTriangle size={17}/>꼭 확인해 주세요</h4>{design.warnings.map((w,i)=><p key={i}>{w}</p>)}</div></>}</div>}
        <footer className="workspace-footer"><span><span className="status-dot"/>{busy?'새 설계를 생성하고 있어요':project?'이 브라우저에서 저장한 설계예요':'직접 돌려보고, 선택하고, 만들어 보세요.'}</span><button onClick={()=>setModal('help')}><CircleHelp size={14}/>이용 안내</button></footer>
      </section>
    </div>
    {notice&&<div className="toast" role="status"><CheckCircle2 size={17}/>{notice}<button aria-label="알림 닫기" onClick={()=>setNotice('')}><X size={15}/></button></div>}
    {modal==='settings'&&<Modal title="제작 조건" onClose={()=>setModal(null)}><p className="modal-description">다음 설계를 생성할 때 참고해요. 현재 설계가 자동으로 바뀌지는 않아요.</p><label className="setting-label" htmlFor="budget">목표 예산</label><select id="budget" value={budget} onChange={e=>setBudget(e.target.value)}>{['10만원 이하','10만~20만원','20만~40만원','40만~80만원','예산보다 기능 우선'].map(v=><option key={v}>{v}</option>)}</select><div className="setting-note"><ShieldCheck size={18}/><p>저전압 교육·실험용 프로토타입을 제안해요. 표시 치수는 mm 단위이며 실제 우주 환경용 설계나 검증된 제작 도면은 제공하지 않아요.</p></div><button className="primary-button" onClick={()=>{setModal(null);setNotice('제작 조건을 적용했어요. 다음 설계부터 반영해요.');}}>조건 적용</button></Modal>}
    {modal==='history'&&<Modal title="저장한 설계" onClose={()=>setModal(null)}><p className="modal-description">이 브라우저에서 생성한 설계를 다시 열 수 있어요. 브라우저 정보를 삭제하거나 다른 기기를 사용하면 목록이 이어지지 않아요.</p>{historyError?<p role="alert" className="form-error">{historyError}</p>:saved.length?<div className="saved-list">{saved.map(p=><button key={p.id} onClick={()=>{void loadProject(p.id).then(()=>setModal(null)).catch(e=>setHistoryError(e.message));}}><Box size={20}/><span><b>{p.title}</b><small>{new Date(p.created_at).toLocaleDateString('ko-KR')}</small></span><ChevronRight size={16}/></button>)}</div>:<div className="empty-state"><Clock3 size={28}/><h3>첫 번째 설계를 기다리고 있어요.</h3><p>아이디어를 입력해 설계를 생성하면 여기에 저장돼요.</p></div>}<button className="primary-button" onClick={()=>{setModal(null);focusPrompt();}}>새 아이디어 입력하기</button></Modal>}
    {modal==='help'&&<Modal title="아이디어에서 첫 설계까지" onClose={()=>setModal(null)}><div className="help-content"><p><b>1. 만들고 싶은 것을 적어요.</b><br/>목적, 크기, 기능, 예산이 구체적일수록 좋아요. 설계 생성 버튼을 누를 때 AI와 구매처 검색을 사용해요.</p><p><b>2. 3D와 부품을 함께 살펴봐요.</b><br/>드래그로 회전하고, 부품을 누르면 설명이 나와요. 눈 아이콘으로 숨기거나 분해 뷰로 배치를 살펴볼 수 있어요.</p><p><b>3. 검증한 뒤 제작해요.</b><br/>이 앱은 기본 도형을 조합한 개념 모델과 미검증 연결도를 제안해요. 실제 치수·공차·강도·회로 시뮬레이션은 검증하지 않아요. 내려받은 STL도 바로 출력하는 완성품이 아니에요.</p><p><b>저장과 구매처</b><br/>생성 결과는 저장되며 이 브라우저에서 다시 열 수 있어요. 구매 링크는 검색 결과·참고 자료이며 호환성이나 재고를 보증하지 않아요. 필요한 경우 전체 설계를 내려받아 보관해 주세요.</p></div><button className="primary-button" onClick={()=>setModal(null)}>설계 둘러보기</button></Modal>}
  </main>;
}

function LayersIcon(){return <Component size={14}/>;}

const pinColor={power:'#ce645a',ground:'#65738a',signal:'#4b75cd'};
function PinList({design,id,onSelect}:{design:Design;id:string;onSelect:(id:string)=>void}) {
  const pins=pinsFor(design,id);
  if(!pins.length)return null;
  return <div className="pin-list"><h4>연결할 핀 ({pins.length})</h4><ul>{pins.map((l,i)=><li key={i} title={l.note}><i style={{background:pinColor[l.kind]}}/><span className="pin">{l.pin}</span><span>→ <button className="link-button" onClick={()=>onSelect(l.otherId)}>{l.otherName}</button> <em>{l.otherPin}</em></span></li>)}</ul></div>;
}

/** AI 없이 규칙만으로 만든 결과이거나 일부 단계가 규칙으로 대신했으면 알린다 (AI 결과처럼 보이지 않게). */
function AiNotice({ ai }: { ai?: Design['ai'] }) {
  if (!ai) return null;
  if (!ai.used) return <p className="ai-notice" role="status"><AlertTriangle size={13}/>AI 없이 규칙만으로 만든 결과예요{ai.reason?` (이유: ${ai.reason})`:''}.</p>;
  if (ai.failed.length) return <p className="ai-notice partial" role="status"><AlertTriangle size={13}/>AI 호출이 실패해 규칙으로 대신한 단계: {ai.failed.join(', ')}</p>;
  return null;
}
