# Better Call Bot Engineering Guardrails

- **Verify source semantics before diagnosing:** Always inspect the actual implementation and state/field definitions before calling behavior a bug or proposing a change (for example, `sprint.py`'s `audit_loop` tracks completed `AUDIT -> BUILD` fix cycles, not total audit passes).
- **Highest engineering value over rushed hacks:** When choosing between options, prefer the informed, durable, containment-preserving design over quick workarounds. Never graft complex new security surfaces (such as a custom WebSocket/CDP client) onto a clean release — use narrow proven fallbacks or open a dedicated `/spec`.
