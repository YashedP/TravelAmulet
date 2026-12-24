---
title: "The model's daily budget is nearly used"
description: "Runbook for TravelAmuletBudgetNearlyUsed"
order: 21
---

# The model's daily budget is nearly used

**Alert:** `TravelAmuletBudgetNearlyUsed`

**What it means.** Model calls cost over $0.80 in 24 hours. The limit is $1 or 200 written answers for a UTC day, whichever comes first.

**What the visitor sees.** Nothing yet. At the limit they get search results without a written answer, with the time when written answers return.

## First Checks

1. Is it many answers or dear ones? Dashboard TravelAmulet, "The language model".

2. What is counted today?

   ```bash
   kubectl -n platform exec postgres-0 -- psql -U postgres -d travelamulet -c 'SELECT * FROM daily_usage ORDER BY 1 DESC LIMIT 5'
   ```

3. One visitor or many? Look at "Turned away" on the dashboard.

## Likely Causes

- Not seen so far: no model is connected yet.
- **Someone asks by script.** The limits for each visitor are ten questions in ten minutes and 20 written answers a day.

## Undo

[Turn it off](launch-day.md#turn-it-off) stops the spending with one command. The site keeps working with search results. [The limits](launch-day.md#the-limits) says how to change them.

## When To Do Nothing

The site is simply popular today. The limit does its work by itself.
