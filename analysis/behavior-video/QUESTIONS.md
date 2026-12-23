# Open questions: behavior-video analysis

One entry per ambiguity: file, the decision faced, what was chosen, and the cost of reworking it
if wrong.

---

## draft · draft-keypoint-definitions

**File:** `config.toml` `[draft.keypoint_definitions]`

**Decision faced:** A vision model needs a written definition of each keypoint. The scheme only
had names.

**Chosen:** Provisional wording for all six. Two need a decision before labelling starts:
`mid_back` (the current `primary_keypoint`; defined as halfway between shoulders and hips along
the spine) and `fiducial` (needs a description of the actual marker).

**Rework if wrong:** low before labelling, high after: changed definitions mean re-drafting and
re-reviewing every frame.

---

## draft · draft-model-choice

**File:** `config.toml` `[draft] model`

**Decision faced:** Which Portkey model drafts the labels. The published ranking
(arXiv 2612.13460) covers mice, not rats on a pole.

**Chosen:** Left as a placeholder, so the command refuses to run. `draft --list-models` ranks what
the key can reach. Compare the top two on about 20 hand-checked frames before drafting the rest.

**Rework if wrong:** low. Responses are cached per model; switching re-drafts and keeps corrections.
