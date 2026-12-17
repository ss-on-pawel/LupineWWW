# Business change approval

`UserProfile.changes_require_approval` controls autonomy independently of role,
location scope and product edition. Default False preserves existing accounts.
The older `asset_changes_require_approval` flag remains historical and is not
reactivated. Administrators manage the new checkbox; an account cannot change its
own approval setting through the account form.

`AssetsConfig.ready()` installs `ChangeQueueMiddleware` after message middleware
without changing client settings files. Known business POST operations are either
executed under source locks or saved as `AssetChangeRequest(operation=command)`.
Unknown writes from restricted accounts fail closed. Authentication, own password,
interface preferences, account administration, read-only reports and the explicit
inventory actions have separate rules. Ordinary card edits opened from inventory
are business changes and still enter the queue.

## Extending business data

- New form fields are preserved automatically, including multi-value POST fields.
  Snapshot conflict detection includes every concrete field and declared M2M on
  the operation's source models. Do not create a parallel direct save endpoint.
- A new mutating route must be registered in `assets/change_queue.py:OPERATIONS`,
  with an explicit feature and source/target scope resolver. Include related rows
  that its operation can overwrite. An unregistered route is denied, not silently
  autonomous. Inventory exceptions are named actions, not a path-prefix bypass.
- These are synchronous domain commands, not a worker/job system. A field that
  introduces external side effects needs an explicit transactional implementation;
  do not send email, make remote calls or delete files before commit.

## Review contract

The command stores a versioned route, arguments, submitted fields, original
query parameters, readable proposal and source snapshots. It never stores an
authenticated session, CSRF token or browser-supplied bypass flag. Uploaded evidence
is private binary data in `ChangeRequestFile`; downloads require ownership or a
reviewer with queue access. Files remain available after rejection.

Approval locks the proposal, current participants and source rows; reloads current
author/reviewer permissions; rejects self-review, inactive authors and stale
snapshots; then invokes the registered domain view with the author's authority
under an internal ContextVar capability. Domain forms and invariants run again.
No ordinary HTTP field/header grants this capability. Business changes, history and
the review decision commit together. New file writes are removed on failed approval;
existing attachment deletion is deferred until commit. Queued imports are atomic:
any bad row rolls back the whole proposed import.

Every item in bulk approval is a separate transaction. Failures include the request
ID and reason. Rejection requires a reason and never applies proposed data.
Turning autonomy on/off affects future submissions and never decides old proposals.

Standard/Enterprise reviewers see the queue. Other users, including Lite accounts,
see only their own requests and attachments. Legacy create/update requests remain
reviewable with their original snapshot checks.

Tests: `manage.py test assets.test_change_queue --settings=config.queue_test_settings`.
The test settings are isolated from client databases/media. PostgreSQL concurrency
tests require the dedicated local test cluster configured in those settings.
