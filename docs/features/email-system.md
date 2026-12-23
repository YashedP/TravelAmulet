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

Sign-in, recent-auth, password-reset, and email-change messages contain a code
only. They never contain an authentication URL, so automated link scanners
cannot consume or approve a challenge. Each flow requires browser-held proof;
recent authentication and email changes are additionally bound to the current
user and session where appropriate.
