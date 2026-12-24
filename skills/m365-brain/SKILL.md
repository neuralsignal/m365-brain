---
name: m365-brain
description: Use the m365-brain CLI over a Microsoft 365 knowledge index — full-text, semantic and hybrid search, entity graph traversal, recent activity; find catalogued files and read them as markdown (OCR for scans); read or write one SharePoint document; resolve dangling person links, compute relationship tiers, list unanswered mail; and draft, reply to or forward email as Outlook drafts through the outbox. Use for any lookup, file read, operational pass or email draft over an m365-brain collection.
license: MIT
compatibility: Requires the m365-brain CLI on PATH and M365_BRAIN_CONFIG set to a config file path. Semantic and hybrid search need index.vector.enabled and the [vector] extra; document conversion needs the [convert] extra; scripts/ocr_extract.py also needs ocrmypdf and tesseract with the language packs you intend to use.
allowed-tools: Bash(m365-brain:*) Bash(python3:*) Read Glob
metadata:
  version: "2.0"
  category: "knowledge"
  homepage: "https://github.com/neuralsignal/m365-brain"
---

# m365-brain

Every command is `m365-brain --config "$M365_BRAIN_CONFIG" …`.

**Results go to stdout. Logs go to stderr.** Pass `--json` whenever you intend
to parse the output; you never need to strip log lines first.

Exit codes: `0` success · `1` an operation failed · `2` bad command line ·
`3` configuration invalid or a name that does not resolve · `4` re-authenticate.
A `3` means fix the config or the name — retrying will not help.

Every verb taking a `--limit` returns `total`, `returned` and `limit`.
**`returned < total` means rows were withheld** — raise `--limit` or ask for the
next `--page`.

## Where things live

    m365-brain --config "$M365_BRAIN_CONFIG" index paths --json

Prints the configured roots, the database path, and the directory each
extractor writes into. **Read this rather than assuming a folder layout** —
every directory name is a config value and none of them is guaranteed.

## Search

    m365-brain --config "$M365_BRAIN_CONFIG" index search "quarterly review" --json
    m365-brain --config "$M365_BRAIN_CONFIG" index search "budget" --search-type hybrid --json
    m365-brain --config "$M365_BRAIN_CONFIG" index search "onboarding" --type note --tag process --json
    m365-brain --config "$M365_BRAIN_CONFIG" index search "roadmap" --field status=open --json
    m365-brain --config "$M365_BRAIN_CONFIG" index search "roadmap" --limit 5 --page 2 --json

`--search-type` is `text` (default), `vector` or `hybrid`. Vector and hybrid
need `index.vector.enabled: true`; with it off they raise naming the key rather
than silently falling back to full text. Query syntax (operators, field
filters, timeframes): `references/search-syntax.md`.

Archived documents are left out and counted in `archived_left_out`; add
`--include-archived` to search them on purpose. They are outdated: never quote
one as the current state.

Each result carries `permalink`, `title`, `type`, `file_path`, `updated_at`,
`score` and `snippet`. `permalink` is the stable identifier; `file_path` moves
when a file moves. A search that returns nothing: retry with
`--search-type hybrid` before concluding the information is absent — full-text
search is exact-token, so a paraphrase or a misspelling will miss.

Note structure (frontmatter, observations, relations): `references/note-format.md`.

## Follow relationships

    m365-brain --config "$M365_BRAIN_CONFIG" index context "Project Atlas" --depth 2 --format json
    m365-brain --config "$M365_BRAIN_CONFIG" index context --permalink project-atlas --depth 1 --format json

Give either the entity name or `--permalink`, never both. The result carries the
entity, its observations, and every edge within `--depth` hops.

## What changed recently

    m365-brain --config "$M365_BRAIN_CONFIG" index recent --timeframe 7d --json
    m365-brain --config "$M365_BRAIN_CONFIG" index recent --timeframe "2 weeks ago" --type meeting --json

## Keep the index current

    m365-brain --config "$M365_BRAIN_CONFIG" index fetch-model
    m365-brain --config "$M365_BRAIN_CONFIG" index sync
    m365-brain --config "$M365_BRAIN_CONFIG" index rebuild --yes

`sync` is checksum-driven and cheap; `rebuild` reparses everything and needs
`--yes`. A file that has gone is pruned on the next sync, so a stale hit means a
sync is due, not that the index is wrong.

## Files

    m365-brain --config "$M365_BRAIN_CONFIG" index catalog list --ext .pdf --json
    m365-brain --config "$M365_BRAIN_CONFIG" index catalog search "invoice" --json
    m365-brain --config "$M365_BRAIN_CONFIG" index catalog resolve "quarterly report"
    m365-brain --config "$M365_BRAIN_CONFIG" index catalog read /path/to/report.docx

`resolve` prints one path and **refuses to guess**: a query matching several
files is an error naming them. `read` converts and prints, **writes nothing**,
and handles PDF, DOCX, PPTX, XLSX, CSV and the other formats under
`converters.backends`.

Empty output for a PDF means a scan with no text layer. Use OCR:

    python3 scripts/ocr_extract.py --input scan.pdf --output scan.md --languages eng+deu

`--languages` is required: the wrong language silently produces plausible
nonsense, so the caller has to say.

## One SharePoint document, both directions

    m365-brain --config "$M365_BRAIN_CONFIG" files pull \
      --profile files --site-hostname contoso.sharepoint.com --site-path /sites/Team \
      --library Documents --item-path reports/status.md --out ./status.md

    m365-brain --config "$M365_BRAIN_CONFIG" files push \
      --profile files --site-hostname contoso.sharepoint.com --site-path /sites/Team \
      --library Documents --item-path reports/status.md --in ./status.md \
      --content-type text/markdown --if-match 'W/"abc123"'

`pull` prints the eTag; `push` requires it and has **no unconditional
overwrite**. A document changed since the pull fails with a 412 and nothing is
written: pull again, merge, push with the new eTag. Never work around a 412.

## Operational passes

**Nothing here has a tunable buried in it.** Every window, threshold, prefix
list, tier boundary and counting rule is a key under `ops:`, mapped in
`references/config-keys.md`. A number that looks wrong is a config edit; a
behaviour you cannot trace to a key is a bug worth reporting. All three passes
report and **write nothing**.

    m365-brain --config "$M365_BRAIN_CONFIG" ops resolve-links --json
    m365-brain --config "$M365_BRAIN_CONFIG" ops tiers --json
    m365-brain --config "$M365_BRAIN_CONFIG" ops triage --timeframe 7d --json

- **resolve-links** matches wikilinks that never resolved against entities of
  `ops.link_resolution.target_types`. Confidence comes from the kind of match:
  `high` (exact identifier or title), `medium` (after normalising case, accents,
  word order; a suggestion for a human), `unresolved`. Apply a match by editing
  the file.
- **tiers** counts interactions per counterparty over `ops.tiers.lookback_days`
  and assigns a rung of `ops.tiers.ladder` (any number of rungs; the terminal one
  has `stale_after_days: null`). The names in `ops.tiers.interaction_sources`
  must be the ones your notes carry; a source nothing writes reports zero
  counterparties, which reads as a quiet quarter rather than a fault. Check with
  `index context --permalink <one item>`.
- **triage** lists inbox messages in the timeframe with no sent message at or
  after them in the same conversation and no rejection record. Fields come from
  `ops.triage.fields` (seven, all required). No "has a question" flag and no word
  count: read the message.

## Email drafts (outbox)

An agent writes an *intent* file; `outbox push` turns it into an Outlook draft;
a human sends it; `outbox reconcile` records what became of it.

    m365-brain --config "$M365_BRAIN_CONFIG" vault path outbox --outbox email.draft
    m365-brain --config "$M365_BRAIN_CONFIG" outbox list --outbox email.draft --json
    m365-brain --config "$M365_BRAIN_CONFIG" outbox push --outbox email.draft
    m365-brain --config "$M365_BRAIN_CONFIG" outbox reconcile --outbox email.draft --json

Email outboxes are `authority: draft_only`: auth profiles holding `Mail.Send`
are refused, so nothing can send. Push one outbox at a time (`email.draft`,
`email.reply`, `email.forward`). Intent format, field rules and gotchas:
`references/email-outbox.md`.
