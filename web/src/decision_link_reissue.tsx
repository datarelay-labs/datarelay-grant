import { useEffect, useRef, useState } from 'react';
import { Button, Card, type AccountProjection } from '@datarelay-labs/foundation';
import { api } from './api';
import { Form, Select, TextArea, useTask, ReviewPanel } from './common';
import type { RequestRow } from './types';

/** Sends one approver a new decision mail and ends every link mailed to them before. */
export function DecisionLinkReissue({ row }: { row: RequestRow }) {
  const task = useTask();
  const [people, setPeople] = useState<AccountProjection[]>([]);
  const [recipient, setRecipient] = useState('');
  const [reason, setReason] = useState('');
  const [reviewing, setReviewing] = useState(false);
  const sending = useRef(false);

  useEffect(() => {
    void task.run(async () => {
      const accounts = await api<AccountProjection[]>('/admin/users');
      setPeople(accounts.filter((account) => account.status === 'enabled' && account.id !== row.requester_id));
    });
  }, [row.id]);
  useEffect(() => { setReviewing(false); }, [row.id, row.revision]);

  const assigned = row.approval_plan?.members ?? [row.approver_id];
  const nameOf = (id: string) => people.find((person) => person.id === id)?.displayName ?? 'this person';

  async function send() {
    if (sending.current) return;
    sending.current = true;
    try {
      await api('/admin/requests/' + encodeURIComponent(row.id) + '/decision-links/reissue', 'POST',
        { recipient_user_id: recipient, reason: reason.trim() });
      setReviewing(false);
      setReason('');
      task.setNotice('A new decision mail is queued for ' + nameOf(recipient) + '. Earlier links no longer work.');
    } finally {
      sending.current = false;
    }
  }

  return <Card title="Send a new decision mail"
    description="Use this when an approver lost the mail, used up the PIN attempts, or the link expired. The request and its deadline do not change.">
    <div className="grant-stack">
      {task.feedback}
      <Form label="Review new decision mail" busy={task.busy} onSubmit={() => {
        if (recipient && reason.trim()) setReviewing(true);
      }}>
        <Select label="Decision mail recipient" value={recipient}
          onChange={(value) => { setRecipient(value); setReviewing(false); }}>
          <option value="">Choose an approver or active substitute</option>
          {people.map((person) => <option key={person.id} value={person.id}>
            {person.displayName}{assigned.includes(person.id) ? ' (assigned)' : ''}</option>)}
        </Select>
        <TextArea label="Reason for the new decision mail" value={reason} required
          onChange={(value) => { setReason(value); setReviewing(false); }} />
      </Form>
      {reviewing && <ReviewPanel title="Confirm new decision mail">
        <p>{nameOf(recipient)} receives new links and a new PIN. All earlier links for this person stop working.</p>
        <div className="grant-actions">
          <Button disabled={task.busy} onClick={() => void task.run(send)}>Confirm and send</Button>
          <Button disabled={task.busy} variant="ghost" onClick={() => setReviewing(false)}>Cancel</Button>
        </div>
      </ReviewPanel>}
    </div>
  </Card>;
}
