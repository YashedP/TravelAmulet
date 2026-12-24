---
title: "The tunnel to Cloudflare is down"
description: "Runbook for TravelAmuletTunnelDown"
order: 7
---

# The tunnel to Cloudflare is down

**Alert:** `TravelAmuletTunnelDown`

**What it means.** `cloudflared` has had none of its four connections to Cloudflare for 5 minutes, or does not answer. It is the only way in.

**What the visitor sees.** Error 1033 or 530 on both addresses.

## First Checks

1. What does it say?

   ```bash
   kubectl -n platform logs deploy/cloudflared --tail=30
   ```

2. Does it run?

   ```bash
   kubectl -n platform get pods -l app.kubernetes.io/name=cloudflared
   ```

3. Do names resolve in the cluster?

   ```bash
   kubectl -n kube-system logs deploy/coredns --tail=20
   ```

## Likely Causes

- **Names do not resolve.** The router's cached replies are refused by Go programs, and two IPv6 resolvers it hands out never answer. Outside names therefore go to a public resolver (`deploy/platform/k3s/coredns.yaml`), and the VM has one too.
- **QUIC.** Packets in the pod network are too small for it, so the tunnel is set to HTTP/2 and IPv4. Someone removed that.
- **The home's internet is down.** Then no message arrives anyway.

## Undo

Revert the last change in `deploy/platform/cloudflared` or `deploy/platform/k3s`.

## When To Do Nothing

The home's internet is down. It connects again by itself.
