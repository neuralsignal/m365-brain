# Email intents

One file per intended email, in the outbox directory for its kind
(`vault path outbox --outbox <kind>`). The **frontmatter is the envelope**; the
**markdown body is the payload's `body`**. Payload models live in
`m365_brain/vault/payloads.py`; every one is `extra="forbid"`, `frozen=True`,
`strict=True`, so a wrong or missing key fails at load naming the field.

```yaml
---
uuid: "reply_to_alice_meeting-follow-up"   # equals the filename stem; 1-64 chars
schema_version: 1
created_at: 2026-05-10T10:00:00Z          # unquoted: a quoted value is a str and strict mode rejects it
created_by: "agent-name"
payload:
  kind: "email.draft"                      # email.draft | email.reply | email.forward
  mailbox: "me"                            # "me" or a UPN; no default
  to:
    - "recipient@example.com"
  cc: []
  bcc: null                                # null = not applicable, [] = empty
  subject: "Meeting follow-up"
  attachments:
    - path: "relative/to/outboxes.attachment_root.xlsx"
  inline_images: null
  include_signature: true
  revises_message_id: null                 # a message id PATCHes that draft (email.draft only)
---

Dear John,

Thank you for the meeting today.
```

## Kinds

| Kind | Requires | Recipients and subject |
|---|---|---|
| `email.draft` | non-empty `to`, `subject` | as written |
| `email.reply` | `in_reply_to`, `reply_all` | Graph derives them; extra `cc` allowed |
| `email.forward` | `in_reply_to`, non-empty `to` | `to`, optional `cc` |

For replies and forwards Graph builds the quoted original server-side; the
dispatcher prepends your text and the signature.

## Rules

- **Validate before pushing.** `outbox list` classifies paths only; a malformed
  payload fails at `push` and is archived as rejected. Validate with
  `m365_brain.vault.intent.parse_intent_file(Path("<intent>"))`, which raises
  `IntentParseError` without claiming the file.
- **Reuse the `uuid` for a retry of the same action**; use a new one for a later
  message. Check pending, inflight and archived intents by source message first.
- **`to`, `cc`, `bcc` are YAML sequences**, never bare strings.
- **No frontmatter `body:` key**: the markdown body is the body.
- **`in_reply_to` is a raw Graph message id** (`AAMk…`). Legacy MAPI EntryIDs
  (hex, `00000000…`) are rejected. The id changes when the source mail moves
  folders, so re-read it right before writing the intent; a stale id fails
  `404 ErrorItemNotFound`.
- **`mailbox` decides where the draft lands.** A UPN means that shared mailbox's
  Drafts folder (needs `Mail.ReadWrite.Shared`), not the personal one.
- **Never write a signature.** `include_signature: true` appends the configured
  `outboxes.email.signature.*`; writing one yourself duplicates it.
- **Inline images** need three keys: `kind_of_ref: "cid"` (required), `cid`
  (matching `<img src="cid:…">`) and `path`.
- **Body**: markdown becomes HTML. Use `***` for a horizontal rule; `<style>`
  blocks are stripped.
- **Attachments** resolve against `outboxes.attachment_root`; a missing file
  fails the intent. Files above `m365.upload.inline_attachment_max_bytes` go
  through an upload session.

## Auth

The email outboxes use a delegated profile with `Mail.ReadWrite` (and
`Mail.ReadWrite.Shared` for shared mailboxes), never `Mail.Send`. Background
token acquisition never prompts: after a scope change run
`auth login --name <profile>` interactively.

## Reconcile verdicts

`sent` · `amended` · `rejected` · `pending`.
