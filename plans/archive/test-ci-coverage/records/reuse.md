---
gist: "Read when: reviewing the metadata test reuse decision and measurements."
---

# Reuse decision

Step 02 retained the existing code and tests. No assertion or test was removed. No cache or shared fixture was added. The baseline measurements and full gate contract are in [baseline.md](baseline.md).

A disposable prototype compared four fresh synthetic Git repositories with one fresh seed and four `shutil.copytree` copies. Both methods include creation of the initial sample and all five Git setup commands. Each copy is a distinct working tree and Git directory. After timing, the probe changed one copy and verified that the other copy retained its bytes and that Git status was dirty only in the changed copy. Three sequential matched runs took 39.154, 38.341 and 38.928 milliseconds for four builds, and 19.480, 18.807 and 18.685 milliseconds for seed plus copies. The apparent savings were 19.674, 19.534 and 20.243 milliseconds. These are microbenchmarks, not full-suite timings. They do not prove all Git behaviors or portability. At about 0.02 seconds against 6.2 seconds native discovery and about 29 seconds warm Docker, the benefit does not justify a new fixture lifecycle and isolation maintenance. No production change follows.

The seed trial is the largest identified eligible repeated setup. The full native profile found 109 secret guard CLI invocations at 4.62 seconds and 12 plan preflight CLI invocations at 0.34 seconds. These are distinct protected control cases, not eligible duplicate assertions. In the inspect group, 40 Git inspection commands and 14 `file` commands covered distinct states and effects. Reusing their results could hide changes to Git, bytes, fallback, or error behavior. The two real Pandoc calls use different formats. The stdio smoke exercises separate real transport, native backends, preview, apply and readback boundaries. It was not profiled in sufficient detail to claim repeated backend calls or cache savings.

This decision makes no claim that a cache refreshes safely. Future reuse needs its own scoped read, parse, validation, snapshot and mutation measurements. It must prove isolation and freshness for changed content, replacement, missing inputs and tampering. Keep separate sources and derivatives, no-dispatch denials, backend failures, exact preview tokens and real stdio registration.

Two scratch probes checked retained positive assertions. Each first passed without intervention. One changed the returned normalized document title and the document test failed on the expected attributes assertion. The other changed the returned Git worktree state and the inspect test failed on its expected clean-state assertion. Each probe restored its patch. These are targeted sensitivity checks, not a substitute for full-gate proof.

The disposable trial and probe scripts and logs are in the execution scratch directory. They use synthetic files and disable Git global and system configuration. Re-run with the same interpreter and isolated YAML dependency described in the baseline. No tracked test or source file changed.
