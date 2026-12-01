---
title: "ADR 0025: One bundled skill"
type: adr
permalink: adr-0025-one-bundled-skill
tags:
  - adr
---

# ADR 0025 — One bundled skill

**Status:** Accepted (2026-12-01). Supersedes the three-skill split in ADR 0022; its naming and
no-environment decisions stand.

## Context

`m365-brain-knowledge`, `m365-brain-files` and `m365-brain-ops` wrapped one CLI with one config
seam. An agent had to pick among three entry points for one tool, and the outbox (email drafts),
the fourth surface, had no skill here at all, so the downstream workspace kept its own.

## Decision

One skill, `skills/m365-brain`, covers every verb: search, graph, catalog and files, ops passes,
and the email outbox. Detail that would push `SKILL.md` past a short read lives in `references/`
(`search-syntax`, `note-format`, `config-keys`, `email-outbox`). `scripts/ocr_extract.py` moves
with it unchanged.

## Consequences

- Adopters who installed the three skills replace them with one directory.
- `scripts/check_structure.py` needs no change: it validates whatever skill directories exist.
