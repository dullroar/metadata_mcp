---
gist: "Read me when: you check the proof that test-levels.toml passes the validator, the full check and the freshness check."
---

# Declare record

runner-commit: 866c80f162ca8697a345dbeb5933a33c8434e8ce
validator: ok
full-level: passed
ids-equal-to-audit: yes
verdict: fresh
regression: python3 scripts/check_context.py, python3 scripts/secret_guard.py --tracked and python3 scripts/plan_preflight.py --all, about 0.45 seconds in total

## Evidence

- Validator: `python3 -I <runner>/lib/levels.py validate test-levels.toml` printed `levels: ok test-levels.toml`.
- Full check: `python3 -I <runner>/lib/checkpoint.py check . test-levels <scratch>/rt/test-levels 618c6a3 --level full` ended with `CHECK PASSED: full at 618c6a385f09 tree bca5acf39ea1`. The Docker suite took 37.9 seconds.
- IDs: `python3 -I <runner>/lib/suite_ids.py compare <audit IDs> <check IDs>` printed `equal: 65 IDs before, 65 IDs after`.
- Freshness: `python3 -I <runner>/lib/evidence.py status . test-levels <scratch>/rt/test-levels` printed `verdict fresh`.
- Report split: the audit says `report-split: no`, so `scripts/test_docker.sh` did not change.
- Skipped check: hosted CI on the exact head is not run here. Next check: open the pull request and read the `context` workflow result.
- Known gap: the Docker image does not copy `test-levels.toml`, so the parity tests skip inside the container. The host gate runs them. Next check: add `test-levels.toml` to the `.dockerignore` allow list in a later plan.
