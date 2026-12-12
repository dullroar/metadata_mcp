---
gist: "Read when: checking the metadata test and CI coverage verification evidence."
---

# Verification

The measured baseline is `90355aea43ff6f7c7f994c9fc187bb5cc81d6231`. The frozen candidate is `7fc6e3f3dc1572d2f56a1986fced0b03aaed28f2`. Both use independent clean Git checkouts. The candidate makes no production or test changes. The [baseline](baseline.md), [assertion map](assertions.md), [reuse decision](reuse.md) and [review](review.md) describe the contract and prior evidence.

## Coverage and isolation

No test or assertion was removed. Existing owners and gate paths remain in the assertion map. The two scratch sensitivity probes in the reuse record changed returned document attributes and Git state. The retained tests failed at their respective intended assertions. Those probes are narrow and do not prove every assertion. Independent fixtures and mutable state remain as in the baseline. No cache was added and no cache freshness claim is made.

The native virtual environment initially lacked PyYAML. The comparison used a scratch environment that provides only the missing system PyYAML alongside the primary environment packages. Git global and system configuration were disabled. Native stdio timed out in the sandbox at baseline. The unmodified native smoke passed outside the sandbox on baseline in 19.25 seconds and candidate in 18.66 seconds. These single executions are not a paired timing comparison. The stock Docker gate also exercised the real transport. Treat the sandbox timeout and the successful runs as separate observations.

## Pipeline

The production and workflow files are unchanged from the baseline. The workflow still runs `controls`, `check` and `docker` on pull requests and pushes to main. The pull request condition controls the range secret checks. The strict ruleset requires all three exact contexts. It also requires a pull request and retains the branch and merge restrictions recorded in the baseline. The workflow has no tag, dispatch, schedule, artifact or deploy route. Existing pins, permissions and step dependencies remain unchanged. No release or publication was run as a part of this verification.

## Paired measurements and case comparison

The stock Docker gate ran once per side to warm the build cache, then in three alternating pairs. All six measured gates passed 57 tests, real stdio smoke and context checks. Their stable test result lines matched within each pair. Wall seconds were baseline 26.79, 26.38 and 26.43, and candidate 27.49, 28.21 and 25.88. Baseline median was 26.43 seconds, range 26.38–26.79. Candidate median was 27.49 seconds, range 25.88–28.21. Paired candidate-minus-baseline differences were +0.70, +1.83 and -0.55 seconds. The directions differ and the ranges overlap. Three samples do not establish a stable speedup or regression. Do not extrapolate these local Docker times to hosted runners.

A separate native harness ran complete discovery on both clean checkouts with Git global and system configuration disabled. Both passed 57 methods and 125 subtests, with zero failed subtests and zero skips. The method and subtest IDs matched after normalizing checkout paths and the generated temporary directory name in one denial case. Raw logs and the harness remain in execution scratch. These counts do not measure assertion coverage.

The local controls and preflight routes passed on both clean checkouts. Both tracked secret-guard runs reported no findings and the same seven unscanned binary inputs. The local range scan reported zero findings, allowed entries and unscanned files. The seven unscanned files remain a coverage limit for the tracked scan.

## Hosted evidence pending

Hosted evidence for the exact PR head is an operator verification and must be checked before completion or merge.

## Hosted implementation candidate

[PR #15](https://github.com/dullroar/metadata_mcp/pull/15) had base `90355aea43ff6f7c7f994c9fc187bb5cc81d6231`, implementation head `7fc6e3f3dc1572d2f56a1986fced0b03aaed28f2` and synthetic candidate `58cc8ef54a1e7157523abac90e4b1822ea8e9f7d`. The candidate had the recorded base and head parents and its tree matched the head tree.

- `.github/workflows/context.yml` attempt 1 completed with `docker` (success), `controls` (success), `check` (success). [Actions run](https://github.com/dullroar/metadata_mcp/actions/runs/49034390349)

The archive update requires an independent exact-head run before merge. The PR keeps that final hosted result and merge record.

Each successful job checked out `58cc8ef54a1e7157523abac90e4b1822ea8e9f7d`. Both pull-request range scans passed. The hosted Docker log shows 57 tests and the real stdio discovery, workflow and native read-back checks passing.
