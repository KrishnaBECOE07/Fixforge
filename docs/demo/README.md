# Payment repair walkthrough

This walkthrough follows a run of the built-in payment fixture using the workbench’s local Python test runner.

| Step | What the workbench shows |
|---|---|
| Start a demo | Select **Run sample repair** from the workbench. |
| Read the issue | A zero-value invoice raises `ZeroDivisionError`. The expected fee rate is `0.0`. |
| Reproduce the bug | In **Test evidence**, expand **Reproduction**. Both existing tests pass on the original code. The two new zero-value tests fail in `payments.py`. |
| Inspect the patch | **Code changes** shows a two-line guard that returns `0.0` before dividing. Negative amounts still raise an error. |
| Verify the patch | The patched copy passes all four named tests. |
| Replay the failure | Restoring the original production code reproduces the same two failures. |
| Approve the patch | The reviewer inspects the evidence and approves the exact patch. FixForge saves the decision with the patch digest. |

Run the same payment case with the [quick start](../../README.md#quick-start). The [evaluation report](../../examples/evaluation/README.md) gives the live-model commands and case results. The [published billing draft](https://github.com/KrishnaBECOE07/Fixforge/pull/12) shows how an approved repository repair appears on GitHub.
