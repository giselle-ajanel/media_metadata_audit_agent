# Evaluation results

Answer key: 101 real issues (60 planted, 41 already in the source data) and 20 decoys. Rules produced 120 candidates.

Rules + agent: 120 of 120 candidates investigated (94 by `gemini-3.5-flash-lite`, 26 by `gemini-3.1-flash-lite`), 0 sent to a human by the fallback (model error or invalid JSON twice). Confidence threshold: 0.85.

| Metric | Rules only | Rules + agent |
|---|---|---|
| Recall: duplicate | 13/13 (100%) | 13/13 (100%) |
| Recall: conflict | 17/17 (100%) | 17/17 (100%) |
| Recall: missing | 45/45 (100%) | 45/45 (100%) |
| Recall: orphan | 12/12 (100%) | 12/12 (100%) |
| Recall: policy_violation | 12/12 (100%) | 12/12 (100%) |
| Recall: suspected_collision | 1/2 (50%) | 1/2 (50%) |
| **Recall: all real issues** | **100/101 (99%)** | **100/101 (99%)** |
| False positives on decoys (lower is better) | 20/20 (100%) | 1/20 (5%) |
| Fix accuracy on recommended items | 60/65 (92%) | 79/79 (100%) |
| Type accuracy on detected issues | 100/100 (100%) | 92/100 (92%) |
| Escalated to a human | 55/120 (46%) | 41/120 (34%) |
| Flags not in the answer key | 0 | 0 |

**How to read it.** Recall counts a real issue as found if it is flagged and not dismissed. A decoy counts as a false positive if it is flagged and not dismissed. Fix accuracy compares the proposed value with the answer key for items marked recommended (for the rules baseline, every hit with a concrete suggested value). Escalated counts items left for a human to decide.
