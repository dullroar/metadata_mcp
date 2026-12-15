# Audit record

base-commit: e1828e1ebb764991e5acb7bff841a1e826903afb
python-version: 3.12.3
suite-command: bash scripts/test_docker.sh
id-format: unittest-verbose
runs: 3
ci-command: context.yml: python3 scripts/check_context.py
ci-command: context.yml: python3 scripts/secret_guard.py --tracked
ci-command: context.yml: python3 scripts/secret_guard.py --range "$BASE_SHA..$HEAD_SHA"
ci-command: context.yml: python3 scripts/secret_guard.py --tracked
ci-command: context.yml: python3 scripts/secret_guard.py --range "$BASE_SHA..$HEAD_SHA"
ci-command: context.yml: python3 scripts/check_context.py
ci-command: context.yml: python3 scripts/plan_preflight.py --all
ci-command: context.yml: bash scripts/test_docker.sh
run-1-seconds: 37.7
run-1-exit: 0
run-1-ids: 65
run-1-id-hash: c648040854a28158
run-2-seconds: 30.4
run-2-exit: 0
run-2-ids: 65
run-2-id-hash: c648040854a28158
run-3-seconds: 28.8
run-3-exit: 0
run-3-ids: 65
run-3-id-hash: c648040854a28158
report-split: no
median-seconds: 30.4
ids-equal: yes
result: pass

## Notes

- This record replaces the first audit. The first audit ran at base commit `dd002d57bfb2056b89bce49d3ad842740c47fb94` and found 57 IDs. Step `f02-declare` added `tests/test_levels_parity.py` (8 tests), so this audit runs at the commit that has it and finds 65 IDs.
- Tests that hosted CI does not run: none. The `context.yml` workflow runs `bash scripts/test_docker.sh`, which runs unittest discovery, `tests/smoke_stdio.py` and `scripts/check_context.py`.
- Commands that could not run on the host: `docker` called directly is not on the agent allowlist. The suite ran through `bash scripts/test_docker.sh`, so this did not block the audit.
- Host-side command without Docker: `python3 scripts/check_context.py`, `python3 scripts/secret_guard.py --tracked` and `python3 scripts/plan_preflight.py --all` run in about 0.45 seconds together. They form the `regression` level. `python3 -m unittest discover -s tests` is not a regression command: on this host the `mcp` package lacks `mcp.server.fastmcp`, so three test modules fail to import.
- The Docker image does not copy `test-levels.toml` (`.dockerignore` excludes it), so the parity tests are skipped inside the container and are counted as skipped IDs. The host gate runs them.
