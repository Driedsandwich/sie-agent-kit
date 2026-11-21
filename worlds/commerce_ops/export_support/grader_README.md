# Private grading material

Give the repair agent only the sibling `task/` directory. Keep this directory
outside its workspace: it contains answers and hidden tests.

```sh
python grader/grade.py path/to/candidate/task
```

The script emits JSON and exits 0 only when all eight bug checks, ordinary
tests, and test-integrity checks pass. Each bug runs the original world's
reproduction and an additional business invariant in a fresh Python process.
Unselected bugs are also checked to catch regressions. No bug arguments on the
export command produces a healthy reference task, still with all hidden tests.

`ground_truth.json` records selected defects, root-cause module and function,
and fix descriptions. `original_tests/` holds the exact exported public tests.
File hashes and AST assertion counts detect missing tests, removed assertions,
and edits that preserve assertion counts. Any edit to an original test is
conservatively reported as potentially weakened and fails integrity; this does
not attempt to prove arbitrary Python assertions semantically equivalent.

The subprocesses isolate imports and disable bytecode writes. This is a local
functional grader, not a security sandbox for hostile candidate code. Run only
trusted candidates, or supply an external execution sandbox.
