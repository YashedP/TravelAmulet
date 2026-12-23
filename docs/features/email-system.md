---
title: "Email System"
description: "Transactional email"
order: 14
---

# Email System

Email supports browser-bound sign-in codes, password recovery, email
changes, and account notifications.

Production sends through Resend. Development can log messages locally so the
same flows can be tested without sending real email. Production requires
`RESEND_API_KEY`; development can leave it empty.

A deployment can start before it has a mail account: any value is accepted, and
only one that begins with `re_`, as every Resend key does, counts as real.

- `public_config.email_enabled` in `GET /v1/session` is `true` only with a real key.
- Without one, production answers `503 email_not_configured` to every request for
  a code: sign-in, recent auth, password reset, and email change. The answer comes
  before any address is looked up, so it says nothing about accounts.
- Development still accepts such requests, because the code is in the log.

Sign-in, recent-auth, password-reset, and email-change messages contain a code
only. They never contain an authentication URL, so automated link scanners
cannot consume or approve a challenge. Each flow requires browser-held proof;
recent authentication and email changes are additionally bound to the current
user and session where appropriate.
