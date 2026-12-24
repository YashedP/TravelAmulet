---
title: "A node is not ready"
description: "Runbook for TravelAmuletNodeNotReady"
order: 8
---

# A node is not ready

**Alert:** `TravelAmuletNodeNotReady`

**What it means.** The control plane has not heard well from a node for 5 minutes. Kubernetes moves nothing: each part may run on one of the two nodes only.

**What the visitor sees.** Without `arch`: no website and no answers, while the API still serves places and changes. Without `amulet`: nothing at all, and then [no news from the cluster](cluster-silent.md) speaks instead.

## First Checks

1. Which one, and since when?

   ```bash
   kubectl get nodes
   kubectl describe node arch | sed -n '/Conditions/,/Addresses/p'
   ```

2. Does the laptop answer?

   ```bash
   ssh arch uptime
   ```

3. What does its agent say?

   ```bash
   ssh arch journalctl -u k3s-agent -n 30 --no-pager
   ```

## Likely Causes

- **Wi-Fi.** The laptop comes back by itself.
- **Missing kernel modules** (`iptables ... missing kernel module?`). The laptop was updated and not restarted, so the modules of the running kernel are gone from the disk. It happened during the install.
- **The disk is full,** or the memory. `kubectl describe` shows the pressure.

## Undo

Kernel modules: unpack the running kernel's package from the pacman cache, as the k3s notes in the home lab's repository describe, or restart the laptop. A restart needs the owner's yes, because other sites run there.

## When To Do Nothing

Under ten minutes, and it is the Wi-Fi.
