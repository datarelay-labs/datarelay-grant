import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card } from '@datarelay-labs/foundation';
import { api } from './api';
import { Form, Select, TextArea, useTask, when, ReviewPanel } from './common';
import type { RequestRow, User } from './types';
import { createCollaborationSubmissionGuard } from './request_collaboration_one_shot';

type CommentKind = NonNullable<RequestRow['comments']>[number]['kind'];
export type CollaborationReview = {
  requestId: string;
  revision: number;
  actorId: string;
  kind: CommentKind;
  body: string;
};

/** The server remains authoritative: these are only the locally visible
 * options, never a grant of access or authorization to send a decision.
 */
export function allowedCollaborationPurposes(
  row: RequestRow, user: User, nowSeconds: number,
): CommentKind[] {
  const purposes: CommentKind[] = ['COMMENT', 'QUESTION'];
  const isPending = ['AWAITING', 'HELD'].includes(row.state)
    && row.deadline > nowSeconds && !row.execution_id;
  const reviewerSeatMatches = row.approver_id === user.id
    || row.approval_plan?.members.includes(user.id) === true
    || Boolean(row.viewer_delegated_for);
  const mayAsk = isPending && row.viewer_can_decide === true
    && reviewerSeatMatches && row.requester_id !== user.id
    && row.collaboration_state !== 'CHANGES_REQUESTED';
  if (mayAsk && row.requester_id) purposes.push('REQUEST_INFO');
  if (mayAsk) purposes.push('REQUEST_CHANGES');
  if (isPending && row.requester_id === user.id
      && row.collaboration_state === 'INFO_REQUESTED') {
    purposes.push('INFO_RESPONSE');
  }
  return purposes;
}

/** Reviewing is pure and read-only: no API request until a separate Confirm. */
export function prepareCollaborationReview(
  row: RequestRow, user: User, kind: CommentKind, body: string, nowSeconds: number,
): CollaborationReview | null {
  if (!allowedCollaborationPurposes(row, user, nowSeconds).includes(kind)
      || !body.trim() || body.length > 2000) return null;
  return { requestId: row.id, revision: row.revision, actorId: user.id, kind, body };
}

export function isCurrentCollaborationReview(
  reviewed: CollaborationReview | null,
  row: RequestRow, user: User, kind: CommentKind, body: string, nowSeconds: number,
): boolean {
  if (!reviewed) return false;
  const current = prepareCollaborationReview(row, user, kind, body, nowSeconds);
  return current !== null
    && reviewed.requestId === current.requestId
    && reviewed.revision === current.revision
    && reviewed.actorId === current.actorId
    && reviewed.kind === current.kind
    && reviewed.body === current.body;
}

/** The POST response already contains the current server-projected request.
 * Use it immediately: a separate failing GET must never make a successful
 * message write look like a failed write or invite duplicate submissions.
 * A failed/ambiguous POST is propagated without retry or local projection.
 */
export async function submitReviewedCollaboration(
  reviewed: CollaborationReview,
  postOnce: (
    path: string, method: 'POST',
    body: { kind: CommentKind; body: string; expected_revision: number },
  ) => Promise<RequestRow>,
  onRecorded: (row: RequestRow) => void,
): Promise<RequestRow> {
  const updated = await postOnce(
    '/requests/' + encodeURIComponent(reviewed.requestId) + '/comments',
    'POST',
    { kind: reviewed.kind, body: reviewed.body, expected_revision: reviewed.revision },
  );
  onRecorded(updated);
  return updated;
}

export function RequestCollaboration({
  row, user, onRecorded,
}: { row: RequestRow; user: User; onRecorded: (row: RequestRow) => void }) {
  const task = useTask();
  const [kind, setKind] = useState<CommentKind>('COMMENT');
  const [body, setBody] = useState('');
  const [reviewed, setReviewed] = useState<CollaborationReview | null>(null);
  const [reviewError, setReviewError] = useState('');
  const submission = useRef(createCollaborationSubmissionGuard());
  const [needsFreshRead, setNeedsFreshRead] = useState(false);
  useEffect(() => {
    submission.current = createCollaborationSubmissionGuard();
    setNeedsFreshRead(false);
    setReviewed(null);
    setBody('');
    setKind('COMMENT');
  }, [row.id, user.id]);
  const allowed = allowedCollaborationPurposes(row, user, Date.now() / 1000);
  // A refreshed request can invalidate a formerly selected approver purpose.
  // Never keep an invisible select value or an old reviewed intent actionable.
  const selectedKind = allowed.includes(kind) ? kind : 'COMMENT';
  const reviewReady = isCurrentCollaborationReview(
    reviewed, row, user, selectedKind, body, Date.now() / 1000,
  );
  const mayAsk = allowed.includes('REQUEST_CHANGES');
  const mayRequestInfo = allowed.includes('REQUEST_INFO');
  const mayRespond = allowed.includes('INFO_RESPONSE');

  function reviewMessage() {
    if (submission.current.blocked()) return;
    const next = prepareCollaborationReview(
      row, user, selectedKind, body, Date.now() / 1000,
    );
    setReviewed(next);
    task.setNotice('');
    setReviewError(next ? '' : 'Choose a currently allowed purpose and enter up to 2000 characters.');
  }

  async function submit() {
    // Verify again immediately before the only POST, including current role,
    // revision, request identity and contents. Backend revision/RBAC remains final.
    if (!reviewed || !isCurrentCollaborationReview(
      reviewed, row, user, selectedKind, body, Date.now() / 1000,
    )) {
      setReviewed(null);
      setReviewError('The request, reviewer or message changed. Review the current message before confirming.');
      return;
    }
    // Claim synchronously inside submitOnce before awaiting the message POST.
    // The POST's projection is checked before parent state is updated.
    const intent = reviewed;
    const attempt = submission.current.submitOnce(
      () => submitReviewedCollaboration(
        intent,
        (path, method, payload) => api<RequestRow>(path, method, payload),
        () => undefined,
      ),
      (projected) => {
        if (projected.id !== intent.requestId
            || projected.revision < intent.revision
            || projected.action_hash !== row.action_hash) {
          throw new Error('COLLABORATION_POST_PROJECTION_MISMATCH');
        }
        onRecorded(projected);
      },
    );
    setReviewed(null);
    setNeedsFreshRead(true);
    if (!await attempt) return;
    setNeedsFreshRead(false);
    setBody('');
    setKind('COMMENT');
    setReviewError('');
    task.setNotice('Message recorded in the request history. No approval or execution occurred.');
  }

  async function refreshAfterUncertainMessage() {
    // A possibly committed message is never retried. Only a fresh role-scoped
    // read of this exact immutable request unlocks a new explicit review.
    const fresh = await api<RequestRow>('/requests/' + encodeURIComponent(row.id));
    if (fresh.id !== row.id || fresh.action_hash !== row.action_hash
        || fresh.revision < row.revision) {
      throw new Error('COLLABORATION_READBACK_MISMATCH');
    }
    if (!submission.current.readSucceeded()) {
      throw new Error('COLLABORATION_POST_STILL_PENDING');
    }
    onRecorded(fresh);
    setNeedsFreshRead(false);
    setReviewed(null);
    setBody('');
    task.setNotice('Request refreshed. Review a new message before submitting.');
  }

  const caption: Record<CommentKind, string> = {
    COMMENT: 'Comment',
    QUESTION: 'Question',
    REQUEST_INFO: 'Request more information',
    REQUEST_CHANGES: 'Request action changes',
    INFO_RESPONSE: 'Provide requested information',
  };

  return <Card title="Request collaboration" description="An immutable discussion around the exact requested action. Questions and comments are not approvals.">
    {task.feedback}
    {needsFreshRead && <Alert tone="warning" title="Refresh request before another message">
      Sending the message was attempted, but its outcome is uncertain;
      inspect the current request instead of sending the same message again.
      <Button variant="secondary" disabled={task.busy}
        onClick={() => void task.run(refreshAfterUncertainMessage)}>Refresh collaboration</Button>
    </Alert>}
    {row.collaboration_state === 'INFO_REQUESTED' && <Alert tone="warning" title="Waiting for requester information">
      Approval is paused until the original requester provides a response.</Alert>}
    {row.collaboration_state === 'CHANGES_REQUESTED' && <Alert tone="warning" title="Action changes requested">
      <p>Approval is blocked. The original action cannot be edited in place.</p>
      {row.requester_id === user.id || user.role === 'admin' ? (
        (row.state === 'CANCELLED' || row.state === 'EXPIRED') ? (
          <p>The original request is no longer active.
            {' '}<a href="#grant-replacement-action">Find Create replacement request</a>
            {' '}under Exact action requiring approval above. Enter a corrected target, then Review and Confirm
            a new request with its own approval history.</p>
        ) : ['AWAITING', 'HELD'].includes(row.state) && !row.execution_id ? (
          <p>Step 1: <a href="#grant-decision-actions">Go to Cancel request</a> above.
            Review the cancellation and select Confirm cancelled; no action is executed.
            Step 2: once cancellation is saved, then create a fresh linked replacement
            using Create replacement request under Exact action requiring approval above.
            Enter the corrected details and review the new request before confirming.</p>
        ) : <p>Review the current request state before taking any new action.</p>
      ) : <p>The original requester must cancel this request and create a new linked
        replacement. Only a fresh reviewed request can receive approval.</p>}
    </Alert>}
    <div className="grant-stack">
      {(row.comments ?? []).map((message) => <div key={message.id} className="grant-timeline">
        <strong>{caption[message.kind]}</strong>
        <small>{when(message.created_at)} · {message.author_id === user.id ? 'You' : message.author_name ?? message.author_id}</small>
        <p>{message.body}</p>
      </div>)}
      {!row.comments?.length && <p>No comments yet. Participants can ask questions or supply safe context.</p>}
    </div>
    <Form label="Review message" variant="secondary" busy={task.busy || needsFreshRead} onSubmit={reviewMessage}>
      <Select label="Message purpose" value={selectedKind} onChange={(value) => {
        setKind(value as CommentKind); setReviewed(null); setReviewError(''); task.setNotice('');
      }}>
        <option value="COMMENT">Comment (does not pause approval)</option>
        <option value="QUESTION">Question (does not pause approval)</option>
        {mayRequestInfo && <option value="REQUEST_INFO">Request information (pauses approval)</option>}
        {mayAsk && <option value="REQUEST_CHANGES">Request changes (requires a new request)</option>}
        {mayRespond && <option value="INFO_RESPONSE">Respond to information request (resumes approval)</option>}
      </Select>
      <TextArea label="Message (up to 2000 characters; no credentials)" value={body}
        onChange={(value) => { setBody(value); setReviewed(null); setReviewError(''); task.setNotice(''); }} required />
      {body.length > 2000 && <p role="alert">Message exceeds 2000 characters. Shorten it before review.</p>}
    </Form>
    {reviewError && <Alert tone="warning" title="Review required">{reviewError}</Alert>}
    {reviewReady && reviewed && !needsFreshRead && <ReviewPanel title="Confirm message">
      <p>{caption[reviewed.kind]}: {reviewed.body}</p>
      <p>Request revision {reviewed.revision}. Request action and execution authority remain unchanged. This message will be retained in the audit trail.</p>
      <Button disabled={task.busy} onClick={() => void task.run(submit)}>Confirm message</Button>
      <Button variant="ghost" disabled={task.busy} onClick={() => setReviewed(null)}>Edit before confirming</Button>
    </ReviewPanel>}
  </Card>;
}
