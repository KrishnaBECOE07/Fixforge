# FixForge walkthrough

[Watch the captioned 76-second video](fixforge-walkthrough.mp4?raw=true). It follows a fresh run of the built-in payment fixture using the workbench’s local Python test runner.

| Time | What the workbench shows |
|---|---|
| 0:00 | Start **Try a live demo** from the workbench. |
| 0:06 | The bug report shows why a zero-value invoice raises `ZeroDivisionError`. The expected fee rate is `0.0`. |
| 0:14 | Both existing tests pass on the original code. The two new zero-value tests fail in `payments.py`, establishing the reproduction. |
| 0:25 | **Code changes** shows a two-line guard that returns `0.0` before dividing. Negative amounts still raise an error. |
| 0:34 | The patched copy passes all four named tests. |
| 0:44 | Restoring the original production code reproduces the same two failures. |
| 0:54 | The reviewer inspects the evidence and approves the exact patch. FixForge saves the decision with the patch digest. |
| 1:06 | The separate Docker evaluation resolved two of four cases with operator-supplied regressions and zero of four with model-written regressions in each of two trials. |

Run the same payment case with the [quick start](../../README.md#quick-start). The [evaluation report](../../examples/evaluation/README.md) gives the live-model commands and case results. The [billing pilot draft](https://github.com/KrishnaBECOE07/Fixforge/pull/6) shows how an approved repository repair appears on GitHub.
