# Vector GS Kernel V1

## What this is
`vector_gs_kernel_v1` is a standalone, semantically rich vector graphic statics kernel built as the shortest path to a working GDGS-like generator before reintegration into the main Bonobo runtime.

It is intentionally more direct than the current Bonobo architecture:
- real kernel objects for `Assembly`, `Node`, `Force`, and `Member`
- Juney-inspired local force-list semantics
- compact operator library
- Juney-style top-level generative rules
- a small random generation loop

## Why it exists
The current Bonobo runtime was accumulating too much adaptation overhead while still not behaving like a rich GDGS-style vector engine. This kernel is a tactical reset:
- recover Juney-like semantics quickly
- make the generator inspectable
- validate generation behavior first
- integrate back later

## Main inspirations from `GDGS`
- local node force lists
- temporary force driven line of action
- member-force transfer between nodes
- force vectors interpreted tail-to-head, with force polygons assembled
  head-to-tail
- applied loads and support reactions treated as upfront boundary forces whose
  external force polygon must close before generation claims global equilibrium
- `CreateNode`, `ExtendNode`, `SplitNode`, connection, projection, and close-system rule ideas
- weighted random rule application over active nodes

## How it differs from the main Bonobo runtime
- it is standalone
- it is not wired into `GrammarAction`, policy baselines, or benchmark harnesses
- it uses direct kernel objects instead of the graph-first runtime
- it optimizes for working vector-GS generation first, not architecture integration

## How to run it
From the repo root:

```bash
python scripts/run_vector_gs_kernel_v1.py --runs 3 --steps 12
```

Artifacts are written to:

```text
experiments/vector_gs_kernel_v1_runs/
```

Each run writes a `kernel_run.json` containing:
- final assembly state
- nodes
- members
- forces
- step trace

## Current scope
Implemented kernel pieces:
- semantic objects
- GDGS-equivalent core force/node/member operators, including signed
  line-of-action selection, member action-reaction transfer, temporary-force
  replacement, and clockwise force ordering
- all top-level rule intents
- compact generation loop
- seedable runner

Still missing before reintegration:
- GDGS-style support/reaction semantics: derive reaction vectors from applied
  loads and support reaction directions, then verify external force-polygon
  closure
- richer close-system behavior across more scenarios
- a viewer adapter for kernel runs

## Force convention target
The kernel should use one force convention everywhere: vectors point from tail
to head in the stored vector direction, and force polygons are checked by placing
vectors head-to-tail. For global equilibrium, authored loads plus solved support
reactions must sum to zero within tolerance. For local equilibrium, member,
load, and reaction forces at a node should close under the same convention.

Until this is implemented completely, artifacts and reports must not imply
GDGS-equivalent equilibrium merely because residual metrics are small.

## GDGS force-class geometry contract
The stored vector is always the physical nodal force from tail to head.
`ForceDirection.TENSION` is `+1` and `ForceDirection.COMPRESSION` is `-1`.
The geometric line of action away from a node is therefore:

```text
outward_direction = force_direction * unit(stored_force_vector)
```

For an accepted member from node A to node B, a tensile force at A points
toward B and a compressive force at A points away from B. The endpoint record
at B is equal and opposite and retains the same tension/compression class.
This is the vector form of GDGS anchoring tension lines at their start and
compression lines at their end.

## Deliberate deviations from the checked-in GDGS code
The following are intentional corrections or bounded safeguards rather than
silent reinterpretations:

- `EquilibrateNode` replaces an existing temporary residual by default before
  computing a new one. Rule 1 explicitly uses its preservation mode so the
  initialized temporary force remains and receives the GDGS closing temporary
  force. This prevents accidental residual compounding in every other caller.
- A zero residual deactivates the node instead of adding a zero-length
  temporary force, because a zero-length force has no usable line of action.
- Rule 4 applies the intended `(FLOAT or END)` condition to both endpoints.
  The checked-in Python condition has operator-precedence behavior that lets
  any `END` target bypass the radius test.
- Rule 6 uses explicit signed rays rather than mutating nodes while searching,
  and two-force resolution checks full equal-and-opposite collinearity rather
  than only a rounded x component. It also preserves the paper's intended
  close phase instead of the checked-in method's final unconditional
  `MyState = Go` overwrite.
- Boundary, duplicate, overlap, and crossing checks are retained as explicit
  admissibility constraints. The original GDGS implementation does not enforce
  all of them during closure.
- Rule 1 follows its intended, uncommented GDGS path: it creates a disconnected
  floating node, initializes the rotated compression temporary force of length
  `2`, and adds its equal-and-opposite temporary closing force. Its placement
  angle controls node position while its rotation parameter independently
  controls the initialized force direction; no member is created by Rule 1.

## Post-port neutral diagnostic
A matched 100-seed diagnostic was run after restoring Rule 1 and the GDGS force
semantics, using `gdgs_node_rule_uniform_v1`, seeds `0..99`, growth limit `4`,
and a 30-step budget on `concurrent_three_force_smoke_v1`.

- benchmark completion: `1/100`
- support-connected runs: `62/100`
- mean final residual magnitude: `17.129442209924935`
- geometrically valid runs: `100/100`
- valid member force classifications: `100/100`

This is a negative but useful result. The earlier force-carrying Rule 1
adaptation was not GDGS-equivalent and had been contributing connectivity. The
faithful disconnected-node operation reduces residual burden but does not fix
the closure bottleneck. No policy or parameter winner should be inferred from
this single-problem diagnostic.

## Rule 6 closure-parity experiment
The preregistered `rule6_closure_parity_v1` experiment separates three meanings
that must not be conflated: removal of active force fronts, structural
verification, and benchmark completion. Each comparator uses seeds `0..99` on
the same planar three-force problem.

| Rule 6 envelope | residual equilibrium | verified terminal completion | geometry valid | axial force class valid |
| --- | ---: | ---: | ---: | ---: |
| strict, uniform, generation count 4 | 1% | 1% | 100% | 100% |
| bounded permissive envelope, uniform, generation count 4 | 58% | 2% | 30% | 54% |
| unbounded permissive envelope, uniform, generation count 4 | 86% | 0% | 9% | 25% |

The permissive behavior is therefore useful as a diagnostic envelope but
unsuitable as production semantics. It approximates selected effects of the
checked-in GDGS implementation; it is not a claim of Rhino-intersection or
line-for-line parity. It closes fronts by connecting the final pair even
when their forces are not axial to the new member, permits crossing members,
and may place closure nodes outside the design domain. The strict verifier
correctly rejects these nominal closures.

The next-step study retained strict Rule 6 and changed only proposal selection
and the user-controlled generation count. At generation count 3, the uniform
GDGS control verified `4/100` runs while the existing topology-independent
entropy-convergent policy verified `17/100` (Wilson 95% interval
`[0.1089, 0.2555]`). All 100 entropy-guided runs remained geometrically valid
and all member classifications remained axial; 80 were support-connected.
The paired completion difference was `+0.13`; 16 seeds completed only under
entropy guidance and 3 only under uniform selection (exact two-sided McNemar
`p=0.004425`). A full repeated 600-run comparison reproduced every canonical
run hash.
This crosses the preregistered 10% point-estimate gate without changing grammar
applicability, graphic-statics operators, or verification. Generation count 1
reached `21/100` under uniform selection but yielded only one verified topology
signature, so it is retained as a low-complexity sensitivity result. The
entropy-convergent configuration advances only as a scenario-specific
candidate; geometry/topology transfer must be tested before any general default
or production-policy claim.

Reproduce the evidence with:

```bash
PYTHONPATH="$PWD/morph_engine" conda run -n morph-engine \
  python scripts/run_rule6_closure_parity.py --runs 100
```

The full local bundle is in
`experiments/vector_gs_rule6_closure_parity_v1/`. Its 600 per-run JSON files
are ignored by Git to avoid publishing bulky generated evidence; the
preregistration, result table, and SHA-256 manifest remain reviewable.
