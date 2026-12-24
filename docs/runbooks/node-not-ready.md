---
title: "A node is not ready"
description: "Runbook for TravelAmuletNodeNotReady"
order: 8
---

# A node is not ready

**Alert:** `TravelAmuletNodeNotReady`

**What it means.** The control plane has not heard well from a node for 5 minutes. It notices after about 50 seconds, so the message comes after 6 to 7 minutes. When it is `arch`, the website and the AI service have moved to `amulet` by then.

**What the visitor sees.** Without `arch`: about a minute and a half without the website and answers, and then everything, with answers of 3 to 4 seconds. New edits wait, and nothing can be deployed ([drill](../failure-drills.md#5-the-laptop-goes-away)). Without `amulet`: nothing at all, and then [no news from the cluster](cluster-silent.md) speaks instead.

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

3. Did the website and the AI service move?

   ```bash
   kubectl -n travelamulet get pods -o wide -l 'app.kubernetes.io/name in (web,ai)'
   ```

   The old pods stay as `Terminating` until the laptop is back.

4. What does its agent say?

   ```bash
   ssh arch journalctl -u k3s-agent -n 30 --no-pager
   ```

## Likely Causes

- **Wi-Fi.** The laptop comes back by itself.
- **Missing kernel modules** (`iptables ... missing kernel module?`). The laptop was updated and not restarted, so the modules of the running kernel are gone from the disk. It happened during the install.
- **The disk is full,** or the memory. `kubectl describe` shows the pressure.

## Undo

Kernel modules: unpack the running kernel's package from the pacman cache, as the k3s notes in the home lab's repository describe, or restart the laptop. A restart needs the owner's yes, because other sites run there.

## Afterwards

**Nothing moves back by itself,** and answers are twice as slow on `amulet`. When `arch` is `Ready` again:

```bash
kubectl get pods -A -o wide | grep -v -E 'Running|Completed'     # does everything on arch run again?
kubectl -n travelamulet delete pod -l 'app.kubernetes.io/name in (web,ai)' --field-selector spec.nodeName=amulet
```

That is about 6 seconds without either. Choose a quiet minute.

## When To Do Nothing

The site answers, and it is the Wi-Fi.
