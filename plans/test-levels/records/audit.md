# Audit record

base-commit: dd002d57bfb2056b89bce49d3ad842740c47fb94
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
run-1-seconds: 35.1
run-1-exit: 0
run-1-ids: 57
run-1-id-hash: 0fb944230c3fb5e6
run-2-seconds: 27.9
run-2-exit: 0
run-2-ids: 57
run-2-id-hash: 0fb944230c3fb5e6
run-3-seconds: 27.5
run-3-exit: 0
run-3-ids: 57
run-3-id-hash: 0fb944230c3fb5e6
report-split: no
median-seconds: 27.9
ids-equal: yes
result: pass

## Notes

- Tests that hosted CI does not run: none. The `context.yml` workflow runs `bash scripts/test_docker.sh`, which runs unittest discovery, `tests/smoke_stdio.py` and `scripts/check_context.py`.
- Commands that could not run on the host: `docker` called directly is not on the agent allowlist. The suite ran through `bash scripts/test_docker.sh`, so this did not block the audit.
- Host-side command without Docker: `python3 -m unittest discover -s tests` runs in about 5.5 seconds (36 tests). It is not a full check. On this host the `mcp` package lacks `mcp.server.fastmcp`, so three test modules fail to import (`test_document_attributes`, `test_inspect_file`, `test_tool_contract`). The Docker image installs the dependencies. A `regression` level needs a host environment with the pinned dependencies. Verify that in `f02-declare`.
