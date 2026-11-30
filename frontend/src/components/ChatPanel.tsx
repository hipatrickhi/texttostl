// 설계를 만든 뒤 대화로 묻고 고치기: 질문 → 답 / 되묻기 / 변경 미리보기 [적용][취소] / 변경 기록과 버전 복원.
// 서버: POST /api/designs/projects/ID/chat (NDJSON), POST …/apply, POST …/revert, GET …/chat
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AlertTriangle, ArrowRight, Check, History, LoaderCircle, RotateCcw, X } from 'lucide-react';
import type { Project } from '../lib/design';
import { readNdjson } from '../lib/ndjson';
import '../chat.css';

type PartChange = { block: string; role: string; before?: { name?: string } | null; after?: { name?: string } | null };
type Issue = { rule_id?: string; message?: string; safety?: boolean };
type ProposalSummary = {
  ok?: boolean; ops_text?: string[]; parts_changed?: PartChange[]; bom_diff_krw?: [number, number];
  new_issues?: Issue[]; new_safety_issues?: Issue[]; nets?: [number, number]; reason?: string;
};
type Msg = {
  role: 'user' | 'assistant' | 'system'; kind?: string; text?: string; options?: string[]; recommend?: string | null;
  proposal?: ProposalSummary; proposal_id?: string; note?: string | null; to_rev?: number; differs?: boolean;
  mode?: string; seq?: number;
};
const failure = '답을 받지 못했어요. 잠시 후 다시 시도해 주세요.';
const won = (n: number) => `${n > 0 ? '+' : ''}${n.toLocaleString('ko-KR')}원`;

function systemText(m: Msg): string {
  if (m.kind === 'applied') return `변경을 적용했어요.${m.note ? ` ${m.note}` : ''}`;
  if (m.kind === 'restored') return `rev ${m.to_rev} 버전으로 되돌렸어요.`;
  return m.text ?? '';
}

function ProposalCard({ msg, busy, onApply, onCancel }: { msg: Msg; busy: boolean; onApply: () => void; onCancel: () => void }) {
  const p = msg.proposal ?? {};
  const diff = p.bom_diff_krw;
  return <div className="chat-proposal">
    <div className="chat-proposal-title">미리보기 · 아직 적용 전이에요</div>
    {p.parts_changed?.length ? <ul>{p.parts_changed.map(c => <li key={c.block}><b>{c.before?.name ?? '없음'}</b><ArrowRight size={12} /><b>{c.after?.name ?? '빠짐'}</b></li>)}</ul> : <p>바뀌는 부품은 없어요.</p>}
    {diff && (diff[0] || diff[1]) ? <p className="chat-proposal-meta">가격 차이 {won(diff[0])} ~ {won(diff[1])}</p> : null}
    {p.nets && p.nets[0] !== p.nets[1] ? <p className="chat-proposal-meta">연결(넷) {p.nets[0]} → {p.nets[1]}개</p> : null}
    {p.new_safety_issues?.length ? <div className="chat-proposal-warn"><AlertTriangle size={14} />{p.new_safety_issues.map((i, k) => <span key={k}>{i.message ?? i.rule_id}</span>)}</div> : null}
    {msg.proposal_id && <div className="chat-proposal-actions">
      <button className="primary-button" disabled={busy} onClick={onApply}><Check size={14} />적용</button>
      <button className="quiet-button" disabled={busy} onClick={onCancel}><X size={14} />취소</button>
    </div>}
  </div>;
}

export default function ChatPanel({ projectId, askRef, askName, onAsked, onApplied }: {
  projectId: string; askRef: string | null; askName?: string; onAsked: () => void; onApplied: (p: Project) => void;
}) {
  const [messages, setMessages] = useState<Msg[]>([]);
  const [versions, setVersions] = useState<number[]>([]);
  const [rev, setRev] = useState<number | null>(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [done, setDone] = useState<string[]>([]);       // 적용·취소한 제안 (버튼을 감춘다)
  const [showVersions, setShowVersions] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const base = `/api/designs/projects/${encodeURIComponent(projectId)}`;

  async function refresh() {
    try {
      const r = await fetch(`${base}/chat`);
      if (!r.ok) return;
      const body = await r.json();
      setMessages(body.messages ?? []); setVersions(body.versions ?? []); setRev(body.rev ?? null);
      setDone((body.messages ?? []).filter((m: Msg & { proposal_id?: string }) => m.kind === 'applied').map((m: Msg & { proposal_id?: string }) => m.proposal_id ?? ''));
    } catch { /* 기록을 못 읽어도 새 대화는 할 수 있다 */ }
  }
  useEffect(() => { setMessages([]); setVersions([]); setError(''); void refresh(); }, [projectId]);
  useEffect(() => { if (askRef) input.current?.focus(); }, [askRef]);
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }); }, [messages, status]);

  async function send(message: string) {
    if (busy || !message.trim()) return;
    setBusy(true); setError(''); setStatus('설계를 살펴보고 있어요.');
    const refs = askRef ? [askRef] : [];
    setMessages(m => [...m, { role: 'user', text: message }]);
    setText('');
    try {
      const r = await fetch(`${base}/chat`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ message, context_refs: refs }) });
      if (!r.ok) { const body = await r.json().catch(() => ({})); throw new Error(body.error || failure); }
      let last: Msg | null = null;
      await readNdjson(r, e => {
        if (e.type === 'status') setStatus(String(e.message ?? ''));
        else last = { ...(e as unknown as Msg), role: 'assistant', kind: e.type };
      });
      if (!last) throw new Error(failure);
      setMessages(m => [...m, last as Msg]);
      onAsked();
    } catch (err) { setError(err instanceof Error ? err.message : failure); } finally { setBusy(false); setStatus(''); }
  }

  async function post(path: string, body: unknown, ok: string) {
    setBusy(true); setError('');
    try {
      const r = await fetch(`${base}/${path}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
      const out = await r.json();
      if (!r.ok) throw new Error(out.error || failure);
      if (out.project) onApplied(out.project as Project);
      setStatus(ok);
      await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : failure); } finally { setBusy(false); window.setTimeout(() => setStatus(''), 2500); }
  }

  function choose(m: Msg, option: string) {
    if (m.kind === 'proposal' && m.proposal_id && option === m.recommend) { void post('apply', { proposal_id: m.proposal_id }, '적용했어요.'); return; }
    void send(option.replace(/ 도 같이 빼기$/, ' 도 빼 줘'));
  }

  function submit(e: FormEvent) { e.preventDefault(); void send(text); }

  return <div className="chat-panel">
    <div className="chat-head"><span>설계에 대해 묻고 고치기</span>
      <button className="icon-btn" title="변경 기록" aria-label="변경 기록과 되돌리기" aria-expanded={showVersions} onClick={() => setShowVersions(!showVersions)}><History size={15} /></button></div>
    {showVersions && <div className="chat-versions">
      <p>되돌릴 수 있는 버전 {rev !== null && <small>(지금 rev {rev})</small>}</p>
      {versions.length ? versions.slice().reverse().map(v => <button key={v} disabled={busy || v === rev} onClick={() => void post('revert', { rev: v }, `rev ${v} 버전으로 되돌렸어요.`)}><RotateCcw size={12} />rev {v} 버전으로 복원</button>) : <small>아직 바꾼 적이 없어요. 변경을 적용하면 그 전 버전이 여기에 남아요.</small>}
    </div>}
    <div className="chat-log" aria-live="polite">
      {messages.map((m, i) => <div key={m.seq ?? i} className={`chat-msg chat-${m.role}${m.kind === 'error' ? ' chat-error' : ''}`}>
        {m.role === 'system' ? <p>{systemText(m)}</p> : <p>{m.text}</p>}
        {m.kind === 'proposal' && <ProposalCard msg={m} busy={busy || done.includes(m.proposal_id ?? '')}
          onApply={() => { void post('apply', { proposal_id: m.proposal_id }, '적용했어요.'); }}
          onCancel={() => setDone(d => [...d, m.proposal_id ?? ''])} />}
        {m.role === 'assistant' && m.options?.length && !(m.kind === 'proposal' && done.includes(m.proposal_id ?? '')) ? <div className="chat-options">
          {m.options.map(o => <button key={o} disabled={busy} className={o === m.recommend ? 'recommended' : ''} onClick={() => choose(m, o)}>{o}{o === m.recommend && <small>추천</small>}</button>)}
        </div> : null}
      </div>)}
      {busy && status && <div className="chat-status" role="status"><LoaderCircle size={13} className="spin" />{status}</div>}
      {!busy && status && <div className="chat-status" role="status"><Check size={13} />{status}</div>}
      <div ref={end} />
    </div>
    {error && <p className="form-error" role="alert">{error}</p>}
    <form className="chat-form" onSubmit={submit}>
      {askRef && <div className="chat-ref">{askName ?? askRef} 에 대해 묻는 중<button type="button" aria-label="선택 해제" onClick={onAsked}><X size={12} /></button></div>}
      <label className="sr-only" htmlFor="chat-input">설계에 대해 묻기</label>
      <textarea id="chat-input" ref={input} rows={2} maxLength={1000} value={text} disabled={busy}
        placeholder={'예: 왜 이 드라이버야? / 모터를 더 센 것으로'} onChange={e => setText(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void send(text); } }} />
      <button className="send-button" type="submit" disabled={busy || !text.trim()} aria-label="보내기">{busy ? <LoaderCircle size={15} className="spin" /> : <ArrowRight size={16} />}</button>
    </form>
  </div>;
}
