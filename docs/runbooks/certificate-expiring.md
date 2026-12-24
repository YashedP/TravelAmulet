---
title: "A certificate ends soon"
description: "Runbook for TravelAmuletCertificateExpiring"
order: 6
---

# A certificate ends soon

**Alert:** `TravelAmuletCertificateExpiring`

**What it means.** The certificate that visitors see ends in under 14 days. Cloudflare makes and renews it, usually a month before its end.

**What the visitor sees.** Nothing yet. After the end, a warning of their browser instead of the page.

## First Checks

1. When does it end?

   ```bash
   echo | openssl s_client -connect travelamulet.yashjani.com:443 -servername travelamulet.yashjani.com 2>/dev/null | openssl x509 -noout -enddate -issuer
   ```

2. Cloudflare, SSL/TLS, Edge Certificates: does it show an error for the zone?

3. Is there a CAA record that keeps the issuer out?

   ```bash
   dig +short CAA yashjani.com
   ```

## Likely Causes

- Not seen so far. Likely are a CAA record, or a zone whose name servers changed.

## Undo

Undo the DNS change that keeps Cloudflare from renewing.

## When To Do Nothing

It still has over 7 days and Cloudflare shows "pending". Look again tomorrow.
