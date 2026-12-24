import { useEffect, useRef, useState, useId, type ReactNode, type FormEvent } from 'react';
import { Alert, Button, StatusBadge } from '@datarelay-labs/foundation';
import { errorText } from './api';
import { formatDisplayEpoch } from './display_timezone';
/** The result of a task. The button that started it is often gone or disabled by
 * now and the page scrolled down, so bring the message into view, and move to it
 * when the keyboard or screen-reader position was lost. */
function Feedback({ error, notice }: { error: string; notice: string }) {
 const box = useRef<HTMLDivElement>(null);
 useEffect(() => {
  if (!box.current || !(error || notice)) return;
  box.current.scrollIntoView?.({ block: 'nearest' });
  if (!document.activeElement || document.activeElement === document.body) box.current.focus({ preventScroll: true });
 }, [error, notice]);
 if (!error && !notice) return null;
 return <div ref={box} tabIndex={-1} role="group" aria-label={error || notice} className="grant-feedback">{error && <Alert tone="critical" title="Unable to complete">{error}</Alert>}{notice && <Alert tone="success">{notice}</Alert>}</div>;
}
/** What will happen, shown before it is confirmed. Alert would read its parts in any
 * order while the page changes; this takes the focus and is then read from the top. */
export function ReviewPanel({ title, children, plain = false }: { title: string; children: ReactNode; plain?: boolean }) {
 const box = useRef<HTMLDivElement>(null);
 useEffect(() => { if (!plain) box.current?.focus(); }, [plain]);
 return <div ref={box} className="dr-alert dr-alert--warning grant-review-panel" {...(plain ? {} : { role: 'region', 'aria-label': title, tabIndex: -1 })}>
  <div><h3 className="dr-alert__title">{title}</h3><div className="dr-alert__content">{children}</div></div>
 </div>;
}
export function useTask() {
 const [busy, setBusy] = useState(false); const [error, setError] = useState(''); const [notice, setNotice] = useState('');
 async function run(task: () => Promise<void>) { if (busy) return; setBusy(true); setError(''); setNotice(''); try { await task(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); } }
 return { busy, error, notice, setNotice, run, feedback: <Feedback error={error} notice={notice} /> };
}
export function Form({ children, busy, disabled = false, onSubmit, label, variant }: { children: ReactNode; busy: boolean; disabled?: boolean; onSubmit: () => void; label: string; variant?: 'secondary' }) {
 return <form className="grant-form" onSubmit={(e: FormEvent) => { e.preventDefault(); if (!busy && !disabled) onSubmit(); }}><fieldset disabled={busy || disabled}>{children}</fieldset><Button type="submit" variant={variant ?? 'primary'} disabled={busy || disabled}>{busy ? 'Working…' : label}</Button></form>;
}
export function Select({ label, value, onChange, children, required = true }: { label: string; value: string; onChange: (value: string) => void; children: ReactNode; required?: boolean }) {
 const id = useId();
 return <div className="grant-field"><label htmlFor={id}>{label}</label><select id={id} required={required} value={value} onChange={e => onChange(e.target.value)}>{children}</select></div>;
}
export function TextArea({ label, value, onChange, required = false }: { label: string; value: string; onChange: (value: string) => void; required?: boolean }) {
 const id = useId();
 return <div className="grant-field"><label htmlFor={id}>{label}</label><textarea id={id} maxLength={12000} required={required} rows={4} value={value} onChange={e => onChange(e.target.value)} /></div>;
}
export function State({ value }: { value: string }) {
 const tone = ['APPROVED', 'DELIVERED', 'REPORTED_SUCCEEDED'].includes(value) ? 'success' : ['DENIED', 'FAILED', 'REPORTED_FAILED'].includes(value) ? 'critical' : ['HELD', 'EXPIRED', 'UNKNOWN'].includes(value) ? 'warning' : 'neutral';
 return <StatusBadge tone={tone}>{value.replaceAll('_', ' ')}</StatusBadge>;
}
export function when(value: number | null | undefined): string { return value ? formatDisplayEpoch(value) : '—'; }
