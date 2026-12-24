
CREATE TABLE IF NOT EXISTS users (
 id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, email TEXT NOT NULL,
 password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','member')),
 enabled INTEGER NOT NULL DEFAULT 1, totp_secret TEXT, totp_last_step INTEGER NOT NULL DEFAULT -1,
 recovery_hashes TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL,
 display_timezone TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
 token_hash TEXT PRIMARY KEY, id TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL REFERENCES users(id),
 created_at REAL NOT NULL, expires_at REAL NOT NULL, last_seen REAL NOT NULL,
 mfa_pending INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS integrations (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, tenant TEXT NOT NULL DEFAULT '',
 destination TEXT NOT NULL, created_at REAL NOT NULL,
 decision_verification_minimum TEXT NOT NULL DEFAULT 'EMAIL_PIN'
  CHECK(decision_verification_minimum IN ('EMAIL_PIN','EMAIL_PIN_PLUS_OTP','EMAIL_PIN_PLUS_MFA'))
);
CREATE TABLE IF NOT EXISTS api_tokens (
 id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
 integration_id TEXT NOT NULL REFERENCES integrations(id), scopes TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS email_templates (
 id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
 subject_template TEXT NOT NULL, body_template TEXT NOT NULL,
 reminder_subject_template TEXT NOT NULL, reminder_body_template TEXT NOT NULL,
 event_templates TEXT NOT NULL, sender_display_name TEXT NOT NULL DEFAULT 'DataRelay Grant',
 design_json TEXT, draft_revision INTEGER NOT NULL DEFAULT 1, published_revision INTEGER,
 enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, integration_id TEXT NOT NULL REFERENCES integrations(id),
 approver_id TEXT NOT NULL REFERENCES users(id), approval_mode TEXT NOT NULL DEFAULT 'SINGLE', approver_group_id TEXT, approvals_required INTEGER, action_kind TEXT NOT NULL,
 email_template_id TEXT REFERENCES email_templates(id),
 deadline_seconds INTEGER NOT NULL, reminder_seconds INTEGER NOT NULL,
 max_reminders INTEGER NOT NULL, grant_seconds INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
 denial_reason_required INTEGER NOT NULL DEFAULT 0 CHECK(denial_reason_required IN (0,1)),
 verification_mode TEXT NOT NULL DEFAULT 'INHERIT'
  CHECK(verification_mode IN ('INHERIT','EMAIL_PIN','EMAIL_PIN_PLUS_OTP','EMAIL_PIN_PLUS_MFA')),
 decision_link_ttl_seconds INTEGER
);
CREATE TABLE IF NOT EXISTS profile_versions (
 id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
 version INTEGER NOT NULL, name TEXT NOT NULL,
 integration_id TEXT NOT NULL REFERENCES integrations(id),
 approver_id TEXT NOT NULL REFERENCES users(id), approval_mode TEXT NOT NULL DEFAULT 'SINGLE', approver_group_id TEXT, approvals_required INTEGER, action_kind TEXT NOT NULL,
 email_template_id TEXT REFERENCES email_templates(id),
 deadline_seconds INTEGER NOT NULL, reminder_seconds INTEGER NOT NULL,
 max_reminders INTEGER NOT NULL, grant_seconds INTEGER NOT NULL,
 tenant_selector TEXT NOT NULL DEFAULT '', environment TEXT NOT NULL DEFAULT '',
 severity TEXT NOT NULL DEFAULT '', risk_level TEXT NOT NULL DEFAULT '',
 denial_reason_required INTEGER NOT NULL DEFAULT 0 CHECK(denial_reason_required IN (0,1)),
 verification_mode TEXT NOT NULL DEFAULT 'INHERIT'
  CHECK(verification_mode IN ('INHERIT','EMAIL_PIN','EMAIL_PIN_PLUS_OTP','EMAIL_PIN_PLUS_MFA')),
 decision_link_ttl_seconds INTEGER,
 lifecycle TEXT NOT NULL CHECK(lifecycle IN ('DRAFT','TESTING','ACTIVE','DISABLED')),
 created_at REAL NOT NULL, updated_at REAL NOT NULL,
 activated_at REAL, disabled_at REAL,
 UNIQUE(profile_id,version)
);
CREATE INDEX IF NOT EXISTS profile_versions_active
 ON profile_versions(lifecycle,integration_id,action_kind);
CREATE TABLE IF NOT EXISTS requests (
 id TEXT PRIMARY KEY, integration_id TEXT NOT NULL REFERENCES integrations(id),
 external_id TEXT NOT NULL, profile_id TEXT NOT NULL REFERENCES profiles(id),
 profile_version_id TEXT REFERENCES profile_versions(id),
 requester_id TEXT REFERENCES users(id), approver_id TEXT NOT NULL REFERENCES users(id), approval_plan TEXT NOT NULL DEFAULT '{}',
 denial_reason_required INTEGER NOT NULL DEFAULT 0 CHECK(denial_reason_required IN (0,1)),
 email_pin_enabled INTEGER NOT NULL DEFAULT 0 CHECK(email_pin_enabled IN (0,1)),
 decision_verification_mode TEXT NOT NULL DEFAULT 'EMAIL_PIN'
  CHECK(decision_verification_mode IN ('EMAIL_PIN','EMAIL_PIN_PLUS_OTP','EMAIL_PIN_PLUS_MFA')),
 decision_link_ttl_seconds INTEGER NOT NULL DEFAULT 604800,
 title TEXT NOT NULL, action TEXT NOT NULL, action_hash TEXT NOT NULL, intake_hash TEXT NOT NULL,
 source TEXT NOT NULL, reason TEXT NOT NULL, predecessor_id TEXT REFERENCES requests(id),
 mail_template TEXT NOT NULL, state TEXT NOT NULL,
 collaboration_state TEXT NOT NULL DEFAULT 'OPEN' CHECK(collaboration_state IN ('OPEN','INFO_REQUESTED','CHANGES_REQUESTED')),
 decision TEXT, decision_actor TEXT, decision_at REAL,
 revision INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, deadline REAL NOT NULL,
 grant_until REAL, grant_seconds INTEGER NOT NULL,
 next_reminder REAL NOT NULL, reminder_seconds INTEGER NOT NULL,
 reminder_count INTEGER NOT NULL DEFAULT 0, max_reminders INTEGER NOT NULL,
 execution_id TEXT, execution_state TEXT NOT NULL DEFAULT 'NOT_STARTED',
 execution_result TEXT, committed_at REAL,
 UNIQUE(integration_id, external_id)
);
CREATE TABLE IF NOT EXISTS audit (
 id TEXT PRIMARY KEY, request_id TEXT, at REAL NOT NULL, actor TEXT NOT NULL,
 action TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_request ON audit(request_id, at);
CREATE TABLE IF NOT EXISTS outbox (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id), kind TEXT NOT NULL,
 event_type TEXT NOT NULL DEFAULT 'legacy',
 revision INTEGER NOT NULL, payload TEXT NOT NULL, destination TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'PENDING', attempts INTEGER NOT NULL DEFAULT 0,
 available_at REAL NOT NULL, lease_token TEXT, lease_until REAL, last_error TEXT,
 delivered_at REAL, created_at REAL NOT NULL,
 sealed_payload INTEGER NOT NULL DEFAULT 0 CHECK(sealed_payload IN (0,1)),
 otp_challenge_id TEXT,
 recipient_id TEXT REFERENCES users(id),
 approval_assignment_id TEXT,
 delegation_id TEXT,
 issuance_id TEXT
);
CREATE INDEX IF NOT EXISTS outbox_ready ON outbox(state, available_at);
CREATE TABLE IF NOT EXISTS rate_limits (key TEXT PRIMARY KEY, hits INTEGER NOT NULL, until REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runtime (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO runtime(key,value) VALUES('paused','0');
INSERT OR IGNORE INTO runtime(key,value) VALUES('notification_brand_name','DataRelay Grant');
INSERT OR IGNORE INTO runtime(key,value) VALUES('notification_sender_display_name','DataRelay Grant');
INSERT OR IGNORE INTO runtime(key,value) VALUES('display_timezone_default','UTC');
CREATE TABLE IF NOT EXISTS approver_groups (
 id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1,
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS approver_group_members (
 group_id TEXT NOT NULL REFERENCES approver_groups(id) ON DELETE CASCADE,
 user_id TEXT NOT NULL REFERENCES users(id), position INTEGER NOT NULL,
 PRIMARY KEY(group_id,user_id), UNIQUE(group_id,position)
);
CREATE TABLE IF NOT EXISTS request_decisions (
 request_id TEXT NOT NULL REFERENCES requests(id), actor_id TEXT NOT NULL REFERENCES users(id),
 decision TEXT NOT NULL CHECK(decision IN ('APPROVED','HELD','DENIED')),
 reason TEXT NOT NULL DEFAULT '', decided_at REAL NOT NULL,
 PRIMARY KEY(request_id,actor_id)
);
CREATE TABLE IF NOT EXISTS approval_assignments (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
 step_id TEXT NOT NULL, approver_id TEXT NOT NULL REFERENCES users(id),
 position INTEGER NOT NULL, assignment_epoch INTEGER NOT NULL DEFAULT 1,
 created_at REAL NOT NULL,
 UNIQUE(request_id,position), UNIQUE(request_id,approver_id)
);
CREATE INDEX IF NOT EXISTS approval_assignments_user ON approval_assignments(approver_id,request_id);
CREATE TABLE IF NOT EXISTS decision_issuances (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
 approval_assignment_id TEXT NOT NULL REFERENCES approval_assignments(id),
 recipient_id TEXT NOT NULL REFERENCES users(id),
 recipient_email_digest TEXT NOT NULL,
 delegation_id TEXT REFERENCES delegations(id),
 generation INTEGER NOT NULL, assignment_epoch INTEGER NOT NULL,
 pin_digest TEXT NOT NULL,
 failed_attempts INTEGER NOT NULL DEFAULT 0,
 state TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(state IN ('ACTIVE','LOCKED','REVOKED','CONSUMED')),
 issued_at REAL NOT NULL, expires_at REAL NOT NULL,
 UNIQUE(approval_assignment_id,recipient_id,generation)
);
CREATE INDEX IF NOT EXISTS decision_issuances_request ON decision_issuances(request_id,state);
CREATE TABLE IF NOT EXISTS decision_intents (
 token_digest TEXT PRIMARY KEY,
 issuance_id TEXT NOT NULL REFERENCES decision_issuances(id),
 outcome TEXT NOT NULL CHECK(outcome IN ('APPROVED','HELD','DENIED')),
 approval_step_id TEXT NOT NULL, assignment_epoch INTEGER NOT NULL,
 action_hash TEXT NOT NULL, expires_at REAL NOT NULL,
 used_at REAL
);
CREATE INDEX IF NOT EXISTS decision_intents_issuance ON decision_intents(issuance_id);
CREATE TABLE IF NOT EXISTS decision_confirmations (
 context_digest TEXT PRIMARY KEY,
 intent_digest TEXT NOT NULL REFERENCES decision_intents(token_digest),
 expires_at REAL NOT NULL, created_at REAL NOT NULL, consumed_at REAL,
 otp_verified_at REAL,
 mfa_verified_at REAL, verified_user_id TEXT REFERENCES users(id),
 mfa_session_id TEXT
);
CREATE TABLE IF NOT EXISTS decision_otp_challenges (
 id TEXT PRIMARY KEY, context_digest TEXT NOT NULL REFERENCES decision_confirmations(context_digest),
 intent_digest TEXT NOT NULL REFERENCES decision_intents(token_digest),
 otp_digest TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(state IN ('ACTIVE','LOCKED','CONSUMED','REVOKED')),
 failed_attempts INTEGER NOT NULL DEFAULT 0,
 issued_at REAL NOT NULL, expires_at REAL NOT NULL, verified_at REAL
);
CREATE INDEX IF NOT EXISTS decision_otp_by_context
 ON decision_otp_challenges(context_digest,issued_at);
CREATE INDEX IF NOT EXISTS decision_confirmations_intent ON decision_confirmations(intent_digest);
CREATE TABLE IF NOT EXISTS request_comments (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
 author_id TEXT NOT NULL REFERENCES users(id),
 kind TEXT NOT NULL CHECK(kind IN ('COMMENT','QUESTION','REQUEST_INFO','REQUEST_CHANGES','INFO_RESPONSE')),
 body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 2000),
 created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS request_comments_by_request
 ON request_comments(request_id,created_at,id);
CREATE TABLE IF NOT EXISTS delegations (
 id TEXT PRIMARY KEY, delegator_id TEXT NOT NULL REFERENCES users(id),
 substitute_id TEXT NOT NULL REFERENCES users(id), starts_at REAL NOT NULL, ends_at REAL NOT NULL,
 created_at REAL NOT NULL, revoked_at REAL
);
CREATE INDEX IF NOT EXISTS delegations_active ON delegations(delegator_id,starts_at,ends_at);
CREATE TABLE IF NOT EXISTS escalations (
 request_id TEXT PRIMARY KEY REFERENCES requests(id),
 target_user_id TEXT REFERENCES users(id),
 target_group_id TEXT REFERENCES approver_groups(id),
 target_members TEXT NOT NULL DEFAULT '[]',
 due_at REAL NOT NULL, fired_at REAL,
 CHECK ((target_user_id IS NOT NULL) != (target_group_id IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS email_template_revisions (
 template_id TEXT NOT NULL REFERENCES email_templates(id), revision INTEGER NOT NULL,
 snapshot TEXT NOT NULL, snapshot_hash TEXT NOT NULL, created_by TEXT NOT NULL,
 created_at REAL NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(template_id,revision)
);
CREATE TABLE IF NOT EXISTS notification_test_attempts (
 actor_id TEXT NOT NULL REFERENCES users(id), attempt_id TEXT NOT NULL,
 template_id TEXT NOT NULL REFERENCES email_templates(id), preview_hash TEXT NOT NULL,
 event_id TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('ATTEMPTED','ACCEPTED','UNKNOWN')),
 created_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(actor_id,attempt_id)
);
CREATE INDEX IF NOT EXISTS notification_test_attempts_recent
 ON notification_test_attempts(actor_id,created_at);
CREATE TABLE IF NOT EXISTS notification_assets (
 id TEXT PRIMARY KEY, media_type TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
 data BLOB NOT NULL, created_by TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outbox_request ON outbox(request_id,created_at);
CREATE INDEX IF NOT EXISTS requests_recent ON requests(created_at,id);
CREATE INDEX IF NOT EXISTS requests_open ON requests(state,deadline);
CREATE INDEX IF NOT EXISTS audit_recent ON audit(at,id);
CREATE INDEX IF NOT EXISTS requests_requester ON requests(requester_id,created_at,id);
PRAGMA user_version=17;
