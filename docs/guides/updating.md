---
title: "Updating"
description: "Take fixes from the boilerplate this API started from"
order: 35
---

# Updating

The Go API started as a copy of a private Go boilerplate at commit `5a88904`.
Billing, goals, blog, newsletter, avatars, and object storage were removed.

This repository is public and the boilerplate is not, so its history was left
out on purpose. The two share no Git ancestry and cannot be merged.

## Take A Fix From The Boilerplate

1. In the boilerplate, write the wanted commits as a patch: `git format-patch`.
2. Replace its module path with `github.com/YashedP/TravelAmulet` in the patch.
3. Apply it here with `git apply --3way` or by hand, and leave out the removed
   subsystems.
4. Give a new boilerplate migration the next free number here. Never change a
   migration that has run on a database that is kept.
5. Check the patch for private names and addresses, then run `make verify`.

Fix a fault in shared code in the boilerplate first, then bring it here.
