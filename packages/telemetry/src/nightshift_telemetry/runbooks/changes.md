# Checking changes

## List what changed

Use list_changes for the time from the start of the recording to the alert. Include releases, settings and flags of every service, not only of the one that raised the alert.

## Test a change before blaming it

Most changes near an incident are harmless. For each candidate, ask three things. Did it happen before the first abnormal value? Does it touch a component that became abnormal? Would it explain the kind of failure that was seen?

Use get_change_diff to see the settings. Then look for something that the change can't explain. If you find it, keep looking.
