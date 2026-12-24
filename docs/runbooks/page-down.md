---
title: "A public page does not answer"
description: "Runbook for TravelAmuletPageDown"
order: 5
---

# A public page does not answer

**Alert:** `TravelAmuletPageDown`

**What it means.** The monitoring machine asked for the website or for `/v1/places/featured` through the internet and got no `200` for 3 minutes.

**What the visitor sees.** The site or its data is gone for them too.

## First Checks

1. Is it down from here?

   ```bash
   curl -sS -o /dev/null -w '%{http_code}\n' https://travelamulet.yashjani.com
   curl -sS -o /dev/null -w '%{http_code}\n' https://travelamulet-api.yashjani.com/v1/places/featured
   curl -sS -o /dev/null -w '%{http_code}\n' https://travelamulet-api.yashjani.com/health
   ```

2. Do the pods run?

   ```bash
   kubectl -n travelamulet get pods -o wide
   ```

3. Is the tunnel connected?

   ```bash
   kubectl -n platform logs deploy/cloudflared --tail=20
   ```

## Likely Causes

- **Only the website, with 503 and "no available server":** its pod `web` is not ready. When the laptop is away it moves by itself within two minutes, before this alert.
- **Only the API's data, and `/health` is fine:** the database. See [the database is down](database-down.md).
- **Both, with 502 or 530:** the tunnel. See [the tunnel is down](tunnel-down.md).
- **Both, and no news from the cluster:** the VM `amulet`.

## Undo

After a deploy: revert it.

## When To Do Nothing

A Cloudflare incident (https://www.cloudflarestatus.com). It ends without us.
