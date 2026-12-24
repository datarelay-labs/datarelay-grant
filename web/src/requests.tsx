import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, TextField } from '@datarelay-labs/foundation';
import { api, errorText } from './api';
import {registerGrantNavigationBlocker,type GrantNavigationIntent} from './grant_navigation';
import { RequestAdminControls } from './request_admin';
import { DecisionLinkReissue } from './decision_link_reissue';
export { RequestList } from './request_inbox';
export type { Filters } from './request_inbox';
import { RequestCollaboration } from './collaboration';
import { RevisionComparison } from './revision_diff';
import { RequestDetailOverview } from './request_detail_overview';
import {
 createRequestDetailReadGate, readScopedRequestDetail,
 currentRouteRequest, acceptCurrentRequestMutation,
} from './request_detail_read_scope';
import {
 createRequestIntakeReadGate, readScopedRequestIntake,
 currentIntakeProjection, type IntakeProjection,
} from './request_intake_read_scope';
import { RequestTaskBackLink } from './request_task_navigation';
import { RequestEvidence } from './request_evidence';
import { RequestDeliveryResendConfirmation, createRequestDeliveryResendReview, canConfirmRequestDeliveryResend, submitReviewedRequestDeliveryResend, createDeliveryResendAttemptGuard, type RequestDeliveryResendIntent } from './request_delivery_resend_review';
import { RequestExecutionReport } from './request_execution_report';
import { recordDecisionThenRead } from './request_decision_receipt';
import { createDecisionAttemptGuard } from './request_decision_attempt';
import { createRequestCreationAttemptGuard } from './request_creation_attempt';
import { eligibleIntakeProfiles, NewRequestPolicyContext, RequestPolicyAvailability, RequestCreationReconciliationNotice } from './request_intake_context';
import { prepareRequestCreationReview, isCurrentRequestCreationReview, submitReviewedRequestCreationWithFreshRead, verifyCreatedRequestReceipt, RequestCreationConfirmation, type NewRequestDraft, type RequestCreationReview } from './request_creation_review';
import { RequestDecisionConfirmation, prepareRequestDecisionReview, isCurrentRequestDecisionReview, type RequestDecisionReview, type RequestDecisionChoice } from './request_decision_review';
import { Form, Select, State, TextArea, useTask, when } from './common';
import { RequestIntakeSteps } from './request_workflow_guide';
import type { Profile, RequestRow, Delivery, Outcome, User } from './types';

type Navigate = (path: string) => void;
export function NewRequest({ navigate, predecessorId, isAdmin = false }: { navigate: Navigate; predecessorId?: string; isAdmin?: boolean }) {
 const intakeGate = useRef(createRequestIntakeReadGate());
 const [loadedContext, setLoadedContext] =
   useState<IntakeProjection<Profile, RequestRow> | null>(null);
 // Old request/policy data cannot be rendered or confirmed after changing
 // the predecessor route, even before React flushes the next useEffect.
 const currentContext = currentIntakeProjection(loadedContext, predecessorId);
 const profiles = currentContext?.profiles ?? [];
 const predecessor = currentContext?.predecessor ?? null;
 const [profile,setProfile] = useState('');
 const [title,setTitle] = useState('');
 const [target,setTarget] = useState('');
 const [parameters,setParameters] = useState('{}');
 const [reason,setReason] = useState('');
 const [external,setExternal] = useState<string>(()=>crypto.randomUUID());
 const [sourceTenant,setSourceTenant]=useState('');
 const [environment,setEnvironment]=useState('');
 const [severity,setSeverity]=useState('');
 const [riskLevel,setRiskLevel]=useState('');
 const task=useTask();
 const [reviewed,setReviewed]=useState<RequestCreationReview | null>(null);
 const createGuard=useRef(createRequestCreationAttemptGuard());
 const [createOutcomeUnknown,setCreateOutcomeUnknown]=useState(false);
 const [reviewError,setReviewError]=useState('');
 const [draftInteracted,setDraftInteracted]=useState(false);
 const [pendingShellExit,setPendingShellExit]=useState(false);
 const shellNavigationIntent=useRef<GrantNavigationIntent|null>(null);
 const shellExitOrigin=useRef<HTMLElement|null>(null);
 const shellExitPrompt=useRef<HTMLDivElement|null>(null);
 // A verified request-create receipt or explicit reconcile action must be
 // able to leave after a POST without a fake destructive-intent confirmation.
 const allowedOutcomeNavigation=useRef<string|null>(null);
 const availableProfiles=eligibleIntakeProfiles(profiles);
 const selected=availableProfiles.find(p=>p.id===profile);
 const draft:NewRequestDraft={
  profile:selected??null,predecessor,predecessorId,title,target,parameters,
  reason,external,sourceTenant,environment,severity,riskLevel,
 };
 // Input handlers are the only cause of an unsaved draft. In particular an
 // automatically generated external ID or an asynchronously prefilled previous
 // request must not manufacture a false 'dirty' form on first load.
 const protectsUnsubmittedDraft=(draftInteracted || reviewed!==null) && !createOutcomeUnknown;
 useEffect(()=>{
  if(!protectsUnsubmittedDraft)return;
  return registerGrantNavigationBlocker((intent)=>{
   if(allowedOutcomeNavigation.current===intent.next){
    allowedOutcomeNavigation.current=null;
    return false;
   }
   if(task.busy || createGuard.current.blocked()){
    task.setNotice('Reconcile the current request creation outcome before leaving. Do not submit again.');
    return true;
   }
   shellExitOrigin.current=document.activeElement as HTMLElement|null;
   shellNavigationIntent.current=intent;
   setPendingShellExit(true);
   return true;
  });
 },[protectsUnsubmittedDraft,task.busy]);
 useEffect(()=>{
  if(!protectsUnsubmittedDraft)return;
  const preventLoss=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue='';};
  window.addEventListener('beforeunload',preventLoss);
  return()=>window.removeEventListener('beforeunload',preventLoss);
 },[protectsUnsubmittedDraft]);
 useEffect(()=>{
  if(pendingShellExit){
   shellExitPrompt.current?.querySelector<HTMLButtonElement>('[data-intake-keep-editing]')?.focus();
  }
 },[pendingShellExit]);
 function keepIntakeEditing(){
  shellNavigationIntent.current?.cancel();
  shellNavigationIntent.current=null;
  setPendingShellExit(false);
  requestAnimationFrame(()=>shellExitOrigin.current?.focus());
 }
 function discardAndLeaveIntake(){
  if(!pendingShellExit||task.busy||createGuard.current.blocked())return;
  const intent=shellNavigationIntent.current;
  shellNavigationIntent.current=null;
  setPendingShellExit(false);
  intent?.proceed();
 }
 function intakeFieldChanged(){
  setDraftInteracted(true);
  shellNavigationIntent.current?.cancel();
  shellNavigationIntent.current=null;
  setPendingShellExit(false);
 }
 function resetReview(){
  setReviewed(null);setReviewError('');task.setNotice('');
 }
 function chooseProfile(id:string){
  resetReview();
  setProfile(id);
  const policy=availableProfiles.find(p=>p.id===id);
  // The source attributes must be explicit; do not silently omit the exact
  // selectors this active policy uses when creating a request from the browser.
  setSourceTenant(policy?.tenant || policy?.tenant_selector || '');
  setEnvironment(policy?.environment || '');
  setSeverity(policy?.severity || '');
  setRiskLevel(policy?.risk_level || '');
 }
 useEffect(()=>{
  intakeGate.current.selectContext(predecessorId);
  shellNavigationIntent.current?.cancel();
  shellNavigationIntent.current=null;
  allowedOutcomeNavigation.current=null;
  setPendingShellExit(false);
  setDraftInteracted(false);
  resetReview();
  setLoadedContext(null);
  setProfile('');setTitle('');setTarget('');setParameters('{}');
  setReason('');setSourceTenant('');setEnvironment('');
  setSeverity('');setRiskLevel('');
  setExternal(crypto.randomUUID());
  // A pre-existing create attempt remains locked: navigation alone must not
  // permit an ambiguous request-create POST to be issued again.
  void readScopedRequestIntake(
    intakeGate.current, predecessorId,
    () => api<Profile[]>('/profiles'),
    () => api<RequestRow>('/requests/'+encodeURIComponent(predecessorId!)),
    (previous) => previous.state==='CANCELLED'
      || (previous.state==='EXPIRED'
        && previous.collaboration_state==='CHANGES_REQUESTED'),
    (loaded) => {
      setLoadedContext(loaded);
      if (loaded.predecessor) {
        const previous=loaded.predecessor;
        setProfile(previous.profile_id);setTitle(previous.title);
        const policy=loaded.profiles.find(p=>p.id===previous.profile_id);
        setSourceTenant(String(previous.source?.tenant_id
          ?? policy?.tenant ?? policy?.tenant_selector ?? ''));
        setEnvironment(String(previous.source?.environment
          ?? policy?.environment ?? ''));
        setSeverity(String(previous.source?.severity
          ?? policy?.severity ?? ''));
        setRiskLevel(String(previous.source?.risk_level
          ?? policy?.risk_level ?? ''));
        setTarget(previous.action.target);
        setParameters(JSON.stringify(previous.action.parameters,null,2));
        setReason(previous.reason);
      }
    },
  ).catch((error) => {
    if (intakeGate.current.isActive(predecessorId)) {
      setReviewError(error instanceof Error
        ? error.message : 'Unable to load current policies and original request.');
    }
  });
 },[predecessorId]);
 function reviewRequest(){
  if (createGuard.current.blocked()) return;
  try{
   const next=prepareRequestCreationReview(draft);
   setReviewed(next);setReviewError('');task.setNotice('');
  }catch(error){
   setReviewed(null);
   setReviewError(error instanceof Error ? error.message : 'Review the current request details.');
  }
 }
 async function submit(){
  if(!reviewed||!isCurrentRequestCreationReview(reviewed,draft)){
   setReviewed(null);
   setReviewError('The request changed. Review the current action and selectors again.');
   return;
  }
  // Claim synchronously before policy GET, not after React marks the button busy.
  // A second Confirm in the same render must never start a second create POST.
  if (!createGuard.current.claim()) return;
  const reviewedNow=reviewed;
  const creationContext=predecessorId;
  setReviewed(null);
  try {
   const row=await submitReviewedRequestCreationWithFreshRead(
   reviewedNow,draft,
   async()=>{
    const currentProfiles=await api<Profile[]>('/profiles');
    // Replacement eligibility is also role-scoped and may change after
    // the requester originally reviewed the predecessor.
    const currentPredecessor=draft.predecessorId
     ? await api<RequestRow>('/requests/'+encodeURIComponent(draft.predecessorId))
     : null;
    if (!intakeGate.current.isActive(creationContext)) {
      throw new Error('REQUEST_CREATION_CONTEXT_CHANGED');
    }
    setLoadedContext({ key: creationContext ?? '',
      profiles: currentProfiles, predecessor: currentPredecessor });
    return {
     policy:currentProfiles.find(p=>p.id===reviewedNow.payload.profile_id),
     predecessor:currentPredecessor,
    };
   },
   (payload)=>{
    if (!intakeGate.current.isActive(creationContext)) {
      throw new Error('REQUEST_CREATION_CONTEXT_CHANGED');
    }
    createGuard.current.markPostStarted();
    setCreateOutcomeUnknown(true);
    return api<RequestRow>('/requests','POST',payload);
   },
   );
   // A creation POST might already have committed. Only the exact reviewed
   // server projection qualifies for navigation; mismatches are not retried.
   const confirmed = verifyCreatedRequestReceipt(reviewedNow, row);
   if (intakeGate.current.isActive(creationContext)) {
     const destination='/requests/'+encodeURIComponent(confirmed.id);
     allowedOutcomeNavigation.current=destination;
     navigate(destination);
   }
  } catch(error) {
   // A failed read-only policy check is safely re-reviewable. A POST that
   // was attempted is not: reconcile My requests rather than retry here.
   const safelyBeforePost = createGuard.current.failed();
   if (!intakeGate.current.isActive(creationContext)) return;
   if (!safelyBeforePost) setCreateOutcomeUnknown(true);
   throw error;
  }
 }
 return <div className="grant-new-request"><Card title="Create an approval request"
  description="Choose a request type, enter the target, and review the administrator-assigned approval plan before submitting.">
  <RequestIntakeSteps policySelected={Boolean(selected)} detailsEntered={Boolean(title.trim() && target.trim())} />
  {task.feedback}
  {predecessorId && !currentContext && !reviewError &&
    <p role="status">Loading original request before editing replacement details…</p>}
  {createOutcomeUnknown && (
    <RequestCreationReconciliationNotice openMyRequests={()=>{
      // An attempted POST is reconciled in My requests; never retry it via
      // this edited intake form merely because the transport timed out.
      allowedOutcomeNavigation.current='/my-requests';
      navigate('/my-requests');
    }} />
  )}
  {pendingShellExit && <div ref={shellExitPrompt} role="alertdialog"
    aria-label="Discard unsaved request?"
    onKeyDown={event=>{
      if(event.key==='Escape'){event.preventDefault();keepIntakeEditing();}
    }}>
    <Alert tone="warning" title="Discard unsaved request?">
      <p>This request has not been submitted. Keep editing to preserve the local
        form, or explicitly discard it and leave. Discard does not create,
        approve or execute a request.</p>
      <div className="grant-actions">
        <Button type="button" variant="secondary" data-intake-keep-editing
          onClick={keepIntakeEditing}>Keep editing</Button>
        <Button type="button" disabled={task.busy||createGuard.current.blocked()}
          onClick={discardAndLeaveIntake}>Discard and leave</Button>
      </div>
    </Alert>
  </div>}
  {predecessor && <p>Replacement for cancelled request <code>{predecessor.id}</code>.
    A new explicit approval is required.</p>}
  <div onChangeCapture={intakeFieldChanged}>
  <Form busy={task.busy || createOutcomeUnknown} disabled={!currentContext}
    onSubmit={reviewRequest} label="Review request">
   <section className="grant-intake-section" aria-label="Choose active request type" id="grant-policy-choice">
    <h3>Step 1 · Choose a request type</h3>
    <p>Pick what you need to request. Grant applies the approvers, notification template, verification and deadline configured by an administrator.</p>
    <Select label="Request type" value={profile} onChange={chooseProfile}>
     <option value="">Select a request type</option>
     {availableProfiles.map(p=><option key={p.id} value={p.id}>{p.name} · {p.action_kind}</option>)}
    </Select>
    <RequestPolicyAvailability loaded={Boolean(currentContext)}
      hasAvailablePolicies={availableProfiles.length > 0} isAdmin={isAdmin}
      loadFailed={!currentContext && Boolean(reviewError)}
      onManagePolicies={() => navigate('/profiles')} />
    <NewRequestPolicyContext profile={selected ?? null} />
   </section>
   <section className="grant-intake-section" aria-label="Describe the requested business action" id="grant-action-details">
    <h3>Step 2 · Tell the reviewer what you need</h3>
    <p>Start with just the request title and the system or asset to change.</p>
    <TextField label="Request title" required maxLength={250} value={title} onChange={e=>{setTitle(e.target.value);resetReview();}}/>
    <p className="grant-intake-field-guide">Example: Restart the reporting service for planned maintenance.</p>
    <TextField label="Target" required maxLength={500} value={target} onChange={e=>{setTarget(e.target.value);resetReview();}}/>
    <p className="grant-intake-field-guide">Example: web-server-03 or reporting-service. Use the exact system or asset name.</p>
    {selected?.tenant&&<p>Tenant scope: {selected.tenant}</p>}
    {selected?.tenant_selector && !selected.tenant &&
     <TextField label="Source tenant" required maxLength={200} value={sourceTenant} onChange={e=>{setSourceTenant(e.target.value);resetReview();}} />}
    {selected?.environment &&
     <TextField label="Environment" required maxLength={200} value={environment} onChange={e=>{setEnvironment(e.target.value);resetReview();}} />}
    {selected?.severity &&
     <TextField label="Severity" required maxLength={200} value={severity} onChange={e=>{setSeverity(e.target.value);resetReview();}} />}
    {selected?.risk_level &&
     <TextField label="Risk level" required maxLength={200} value={riskLevel} onChange={e=>{setRiskLevel(e.target.value);resetReview();}} />}
    <TextArea label="Reason" value={reason} onChange={v=>{setReason(v);resetReview();}}/>
    <p className="grant-intake-field-guide">Optional: explain why the change is needed and what the reviewer should check.</p>
    <details className="grant-intake-advanced" key={predecessorId || 'new'} open={predecessorId ? true : undefined}>
      <summary>Advanced integration details</summary>
      <div>
        <p className="grant-intake-field-guide">The request ID is generated automatically. Leave parameters as {'{}'} unless the policy needs an exact JSON object. Never enter passwords or API keys.</p>
        <TextField label="External request ID" required maxLength={200} value={external} onChange={e=>{setExternal(e.target.value);resetReview();}}/>
        <TextArea label="Action parameters (JSON object; no credentials)" value={parameters} onChange={v=>{setParameters(v);resetReview();}} required/>
      </div>
    </details>
   </section>
   <section className="grant-intake-section" aria-label="Review before creating" id="grant-request-review">
    <h3>Step 3 · Review, then confirm</h3>
    <p className="grant-intake-review-note">Select <strong>Review request</strong> below to check the request type, assigned approval plan, action and target. Review does not submit anything. A separate confirmation appears below the form; read it before selecting <strong>Confirm create request</strong>.</p>
   </section>
  </Form>
  </div>
  {reviewError && <Alert tone="warning" title="Review required">{reviewError}</Alert>}
  <RequestCreationConfirmation reviewed={createOutcomeUnknown ? null : reviewed} draft={draft} busy={task.busy || createOutcomeUnknown || !currentContext}
    onConfirm={()=>void task.run(submit)} onBack={()=>setReviewed(null)} />
 </Card></div>;
}
export function RequestDetail({ id, user, navigate }: { id: string; user: User; navigate: Navigate }) {
 const [storedRow, setRow] = useState<RequestRow | null>(null);
 // An old route's saved row is never actionable during the first render
 // after navigation, even before the next useEffect has invalidated its GET.
 const row = currentRouteRequest(storedRow, id);
 const readGate = useRef(createRequestDetailReadGate());
 const [loadError, setLoadError] = useState('');
 const [reason, setReason] = useState('');
 const [reviewed, setReviewed] = useState<RequestDecisionReview | null>(null);
 const decisionReviewTrigger = useRef<HTMLElement | null>(null);
 const decisionGuard = useRef(createDecisionAttemptGuard());
 const [decisionMustRefresh, setDecisionMustRefresh] = useState(false);
 const [pendingResend, setPendingResend] = useState<RequestDeliveryResendIntent | null>(null);
 const resendGate = useRef(createDeliveryResendAttemptGuard());
 const [resendAttempted, setResendAttempted] = useState<string[]>([]);
 const task = useTask();
 async function load(): Promise<boolean> {
  if (!readGate.current.isActive(id)) return false;
  setReviewed(null);
  setPendingResend(null);
  return readScopedRequestDetail(
    readGate.current, id,
    () => api<RequestRow>('/requests/' + encodeURIComponent(id)),
    (current) => {
      setRow(current);
      // A successful current role-scoped GET clears a previous load error.
      setLoadError('');
      if (decisionGuard.current.readSucceeded()) setDecisionMustRefresh(false);
    },
  );
 }
 useEffect(() => {
  readGate.current.selectRequest(id);
  setLoadError('');
  decisionGuard.current = createDecisionAttemptGuard();
  resendGate.current = createDeliveryResendAttemptGuard();
  setDecisionMustRefresh(false);
  setRow(null);
  setPendingResend(null);
  setResendAttempted([]);
  // Initial loading must not be skipped by an old route's useTask busy flag.
  // The read gate drops any superseded result/error from another route.
  void load().catch((error) => {
    if (readGate.current.isActive(id)) setLoadError(errorText(error));
  });
 }, [id]);
 function chooseForReview(choice: RequestDecisionChoice) {
  if (!row || decisionGuard.current.blocked()) return;
  decisionReviewTrigger.current =
    document.activeElement instanceof HTMLElement ? document.activeElement : null;
  setReviewed(prepareRequestDecisionReview(
    row, user, choice, reason, Date.now() / 1000,
  ));
 }
 const decide = async () => {
  if (!row || !reviewed || !isCurrentRequestDecisionReview(
    reviewed, row, user, reason, Date.now() / 1000,
  )) {
    setReviewed(null);
    return;
  }
  // Claim before any await or React rerender; both cancellation and decisions
  // must remain one-shot even on a double click or an ambiguous POST.
  const actionGuard = decisionGuard.current;
  if (!actionGuard.claim()) return;
  // This exact request's attempt guard cannot be replaced by a later route
  // before the pending POST completes or fails.
  readGate.current.invalidateCurrent(id);
  // The reviewed values, not mutable form state, are the only POST payload.
  const selected = reviewed;
  setReviewed(null);
  setDecisionMustRefresh(true);
  let outcome: { row: RequestRow; refreshed: boolean };
  try {
    outcome = await recordDecisionThenRead(
      () => api<RequestRow>(
        '/requests/' + encodeURIComponent(selected.requestId)
          + (selected.choice === 'CANCELLED' ? '/cancel' : '/decision'),
        'POST',
        { expected_revision: selected.revision, reason: selected.reason,
          ...(selected.choice === 'CANCELLED' ? {} : { decision: selected.choice }) },
      ),
      () => api<RequestRow>('/requests/' + encodeURIComponent(selected.requestId)),
      selected,
    );
    actionGuard.complete(outcome.refreshed);
  } catch (error) {
    // A failed or ambiguous POST cannot be retried until an explicit fresh GET.
    actionGuard.complete(false);
    // The original request may have changed or failed; never surface its
    // old operation's error in a newly selected request workspace.
    if (!readGate.current.isActive(selected.requestId)) return;
    throw error;
  }
  if (!acceptCurrentRequestMutation(readGate.current, selected.requestId,
    outcome.row, setRow)) return;
  setDecisionMustRefresh(actionGuard.blocked());
  setReason('');
  task.setNotice(outcome.refreshed
    ? 'Recorded. Delivery and execution are tracked separately.'
    : 'Decision recorded by the server. Updated details could not be refreshed; refresh before another action. Delivery and execution remain separate.');
 };
 function reviewDeliveryResend(delivery: Delivery) {
  if (!row || user.role !== 'admin' || resendAttempted.includes(delivery.id)
      || resendGate.current.blocked(delivery.id)) return;
  setPendingResend(createRequestDeliveryResendReview(row, delivery));
 }
 async function confirmDeliveryResend() {
  const intent = pendingResend;
  if (!intent) return;
  if (!canConfirmRequestDeliveryResend(intent, row, user.role === 'admin')) {
   setPendingResend(null);
   throw new Error('DELIVERY_CHANGED_REVIEW_REQUIRED');
  }
  // A sync claim before the role-scoped GET closes the same-render
  // double-Confirm window, which asynchronous React busy state cannot close.
  const attemptGate = resendGate.current;
  if (!attemptGate.claim(intent.deliveryId)) return;
  readGate.current.invalidateCurrent(intent.requestId);
  // Hide a previously reviewed resend even when its outcome is ambiguous.
  // Only an explicit successful Refresh re-enables review of that delivery.
  setPendingResend(null);
  setResendAttempted((current) => current.includes(intent.deliveryId)
   ? current : [...current, intent.deliveryId]);
  try {
   await submitReviewedRequestDeliveryResend(
    intent, user.role === 'admin',
    (requestId) => api<RequestRow>('/requests/' + encodeURIComponent(requestId)),
    (deliveryId) => api('/deliveries/' + encodeURIComponent(deliveryId) + '/resend', 'POST'),
   );
  } finally {
   // Failed GET/uncertain POST remains latched until explicit Refresh.
   attemptGate.settled();
  }
  if (!readGate.current.isActive(intent.requestId)) return;
  try {
   const accepted = await load();
   if (!accepted || !readGate.current.isActive(intent.requestId)) return;
   task.setNotice('Notification resend scheduled. This does not approve or execute the requested action.');
  } catch {
   if (!readGate.current.isActive(intent.requestId)) return;
   task.setNotice('Notification resend accepted, but updated delivery history could not be loaded. Refresh before reviewing another resend; no approval or external action was executed.');
  }
 }
 const actionable = row && ['AWAITING','HELD'].includes(row.state) && row.deadline * 1000 > Date.now();
 const canDecide = actionable && row.viewer_can_decide === true && row.collaboration_state === 'OPEN' && row.requester_id !== user.id;
 const canCancel = row && !row.execution_id && !['CANCELLED','DENIED','EXPIRED'].includes(row.state) && (row.requester_id === user.id || user.role === 'admin');
 const canReplace = row &&
  (row.state === 'CANCELLED' || (row.state === 'EXPIRED' && row.collaboration_state === 'CHANGES_REQUESTED')) &&
  (row.requester_id === user.id || user.role === 'admin');
 const decision = decisionMustRefresh ? !task.busy && <Alert tone="warning" title="Refresh required before another decision">A human decision or cancellation was attempted. A possible server write is never repeated automatically. Use Refresh to load the current request before reviewing another action.</Alert>
 : row && (canDecide || canCancel) && <section id="grant-decision-actions" aria-label="Choose a reviewed decision"><Card
  title={canDecide ? 'Your decision' : 'Cancel this request'}
  description={canDecide ? `Decide by ${when(row.deadline)}. You confirm your choice in a second step.` : undefined}>
  <TextArea label="Decision or cancellation reason (maximum 2000 characters)"
    value={reason} onChange={(value) => { setReason(value); setReviewed(null); }} />
  {reason.length > 2000 && <Alert tone="warning" title="Reason is too long">
    Enter no more than 2000 characters before choosing an action.
  </Alert>}
  <div className="grant-actions">
    {canDecide && (['APPROVED','HELD','DENIED'] as Outcome[]).map((choice) =>
      <Button key={choice} variant={choice==='APPROVED'?'primary':choice==='DENIED'?'danger':'secondary'}
        disabled={task.busy || reason.length > 2000}
        onClick={()=>chooseForReview(choice)}>
        {choice==='APPROVED'?'Approve':choice==='HELD'?'Hold':'Deny'}
      </Button>)}
    {canCancel && <Button variant="danger" disabled={task.busy || reason.length > 2000}
      onClick={()=>chooseForReview('CANCELLED')}>Cancel request</Button>}
  </div>
  <RequestDecisionConfirmation row={row} user={user} reviewed={reviewed}
    reason={reason} nowSeconds={Date.now() / 1000} busy={task.busy}
    onConfirm={()=>void task.run(decide)} onBack={() => {
      setReviewed(null);
      decisionReviewTrigger.current?.focus({ preventScroll: true });
      decisionReviewTrigger.current = null;
    }} />
 </Card></section>;
 return <div className="grant-stack">{task.feedback}
 {loadError && <Alert tone="warning" title="Unable to load this request">{loadError}</Alert>}
 {!row && !loadError && <p role="status" className="grant-intake-field-guide">Loading request details…</p>}
 <div className="grant-actions"><RequestTaskBackLink row={row} user={user} navigate={navigate} /><Button variant="secondary" disabled={task.busy} onClick={()=>void task.run(async()=>{
 const accepted = await load();
 if (accepted && resendGate.current.readSucceeded()) setResendAttempted([]);
 })}>Refresh</Button></div>{row && <>
 <RequestDetailOverview row={row} canReplace={Boolean(canReplace)} navigate={navigate}
  beforeStatus={<>{row.predecessor_id && <RevisionComparison requestId={row.id} />}{canDecide && decision}</>} />
 {row.escalation && <Card title="Escalation status"><dl className="grant-facts"><dt>Escalation target</dt><dd>{row.escalation.target_group_id ? 'Approver group' : 'Approver'} · {row.escalation.target_members.length} member(s)</dd><dt>Escalation due</dt><dd>{when(row.escalation.due_at)}</dd><dt>Applied at</dt><dd>{when(row.escalation.fired_at)}</dd></dl><p>Escalation changes only who may decide; it never executes the requested action.</p></Card>}
 {!canDecide && decision}
 <RequestCollaboration row={row} user={user} onRecorded={(updated) => {
   if (acceptCurrentRequestMutation(readGate.current, id, updated, setRow)) setReviewed(null);
 }} />
 {user.role === 'admin' && actionable && <DecisionLinkReissue row={row} />}
 {user.role === 'admin' && actionable && <RequestAdminControls
   row={row} onReload={async () => { await load(); }}
   onRecorded={(updated) => {
     if (!acceptCurrentRequestMutation(readGate.current, id, updated, setRow)) return;
     setReviewed(null); setPendingResend(null);
   }}
   onReadbackUnavailable={(acknowledged) => {
     if (!readGate.current.invalidateCurrent(id)) return;
     setRow(null);
     setReviewed(null);
     setPendingResend(null);
     task.setNotice(acknowledged
       ? 'Approval routing was acknowledged by the server, but current details could not be read. Refresh before another routing change. This did not execute the action.'
       : 'The change of approvers could not be verified for this request. Do not repeat it. Refresh and inspect the request history before any new routing change.');
   }}
 />}
 <RequestExecutionReport row={row} />
 <RequestEvidence
   row={row}
   isAdmin={user.role === 'admin'}
   busy={task.busy}
   onReviewResend={reviewDeliveryResend}
   blockedResendIds={resendAttempted}
   resendConfirmation={<RequestDeliveryResendConfirmation
     row={row}
     isAdmin={user.role === 'admin'}
     intent={pendingResend}
     busy={task.busy}
     onCancel={()=>setPendingResend(null)}
     onConfirm={()=>void task.run(confirmDeliveryResend)}
   />}
 /></>}</div>;
}
