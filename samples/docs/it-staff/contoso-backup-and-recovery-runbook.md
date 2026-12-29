# Contoso backup and recovery runbook (sample, IT staff only)

Fictional sample document. Restricted to IT staff.

## Backups

- Servers are backed up every night, and backups are kept for 35 days.
- An immutable copy, which nobody can change or delete, is kept for 14 days.
- For tier 1 systems the recovery point objective is 24 hours and the recovery time objective is
  8 hours.

## Restores

- Restore tests run every quarter in the **SANDPIPER** environment.
- Employees' restore requests need their manager's approval.
- Only the infrastructure manager approves a restore of a tier 1 system.
