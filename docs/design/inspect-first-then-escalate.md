---
gist: "Read when: changing inspect_file output, defaults for verbosity or nested metadata, or Git blame handling."
---

# Inspect first, escalate deliberately

**Decision.** Start with `inspect_file` for compact filesystem, content-type, and Git context. Verbose or format-specific reads are intentional escalation, not default context. Git blame is opt-in and limited to a requested line range. The server does not expose full nested metadata. Use a bounded field selection when you need more detail. Filesystem, content-type, and Git probe failures are isolated so one unavailable source does not suppress the others.
