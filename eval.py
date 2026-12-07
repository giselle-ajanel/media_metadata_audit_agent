"""Score the pipeline against data/answer_key.csv and write eval_results.md.

Run: python eval.py            (rules-only baseline + rules plus agent, from data/proposals.jsonl)
     python eval.py --no-llm   (rules-only baseline, offline and free)
"""
import argparse
import json
from collections import Counter

import pandas as pd

import config
import rules

TYPES = ["duplicate", "conflict", "missing", "orphan", "policy_violation", "suspected_collision"]


def key_of(entity: str, field: str) -> tuple:
    return entity.strip().lower(), field


def same_fix(proposed: str, correct: str) -> bool:
    return rules.normalize(proposed) == rules.normalize(correct)


def score(answer_key: pd.DataFrame, results: dict) -> dict:
    """results maps (entity, field) -> {"flagged": bool, "fix": str, "status": str, "classification": str}."""
    real, decoys = answer_key[~answer_key.is_decoy], answer_key[answer_key.is_decoy]
    hit = lambda r: results.get(key_of(r.entity, r.field), {}).get("flagged", False)

    recall = {}
    for t in TYPES:
        rows = real[real.type == t]
        found = sum(hit(r) for r in rows.itertuples())
        recall[t] = (found, len(rows))
    flagged_decoys = sum(hit(r) for r in decoys.itertuples())

    recommended = [(r, results[key_of(r.entity, r.field)]) for r in answer_key.itertuples()
                   if results.get(key_of(r.entity, r.field), {}).get("status") == "recommended"]
    fixes_right = sum(same_fix(res["fix"], r.correct_value) for r, res in recommended)
    typed = [(r, results[key_of(r.entity, r.field)]) for r in real.itertuples() if hit(r)]
    type_right = sum(res["classification"] == r.type for r, res in typed)
    statuses = [v["status"] for v in results.values()]
    keys = {key_of(e, f) for e, f in zip(answer_key.entity, answer_key.field)}
    return {
        "recall": recall,
        "recall_total": (sum(f for f, _ in recall.values()), len(real)),
        "decoy_fp": (flagged_decoys, len(decoys)),
        "fix_accuracy": (fixes_right, len(recommended)),
        "type_accuracy": (type_right, len(typed)),
        "escalated": (statuses.count("escalated"), len(statuses)),
        "unlabeled": sum(k not in keys for k in results),
    }


def rules_results(candidates: list[dict]) -> dict:
    """Baseline: every rule hit counts as an issue; a concrete suggested fix counts as 'recommended'."""
    return {key_of(c["entity"], c["field"]): {
        "flagged": True, "fix": c["suggested_fix"], "classification": c["type"],
        "status": "escalated" if c["suggested_fix"] == "needs_human" else "recommended"} for c in candidates}


def agent_results(proposals: list[dict]) -> dict:
    """The agent can dismiss a rule hit (false_alarm); that counts as not flagged unless code escalated it."""
    return {key_of(p["entity"], p["field"]): {
        # Dismissed only if the agent called it a false alarm AND it isn't waiting for a human.
        "flagged": p["classification"] != "false_alarm" or p["status"] == "escalated", "fix": p["proposed_fix"],
        "classification": p["classification"], "status": p["status"]} for p in proposals}


def pct(pair) -> str:
    n, d = pair
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "n/a"


def report(scores: dict) -> str:
    names = list(scores)
    head = "| Metric | " + " | ".join(names) + " |\n|---|" + "---|" * len(names) + "\n"
    row = lambda label, f: f"| {label} | " + " | ".join(f(s) for s in scores.values()) + " |\n"
    out = head
    for t in TYPES:
        out += row(f"Recall: {t}", lambda s, t=t: pct(s["recall"][t]))
    out += row("**Recall: all real issues**", lambda s: f"**{pct(s['recall_total'])}**")
    out += row("False positives on decoys (lower is better)", lambda s: pct(s["decoy_fp"]))
    out += row("Fix accuracy on recommended items", lambda s: pct(s["fix_accuracy"]))
    out += row("Type accuracy on detected issues", lambda s: pct(s["type_accuracy"]))
    out += row("Escalated to a human", lambda s: pct(s["escalated"]))
    out += row("Flags not in the answer key", lambda s: str(s["unlabeled"]))
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-llm", action="store_true", help="rules-only baseline; no API calls")
    args = parser.parse_args()

    answer_key = pd.read_csv(config.DATA_DIR / "answer_key.csv", dtype=str, keep_default_na=False)
    answer_key["is_decoy"] = answer_key.is_decoy == "True"
    candidates = rules.run()
    scores = {"Rules only": score(answer_key, rules_results(candidates))}

    note = "Rules only (`--no-llm`)."
    path = config.DATA_DIR / "proposals.jsonl"
    if not args.no_llm:
        if not path.exists():
            raise SystemExit("No data/proposals.jsonl yet. Run python agent.py first, or use --no-llm.")
        proposals = [json.loads(line) for line in path.open()]
        if len(proposals) < len(candidates):
            print(f"Warning: only {len(proposals)} of {len(candidates)} candidates have agent proposals.")
        # A rule hit the agent hasn't investigated yet stays flagged and waits for a human.
        combined = {k: {**v, "status": "escalated"} for k, v in rules_results(candidates).items()}
        combined.update(agent_results(proposals))
        scores["Rules + agent"] = score(answer_key, combined)
        counts = Counter(p.get("model", config.GEMINI_MODEL) for p in proposals)
        models = ", ".join(f"{n} by `{m}`" for m, n in counts.most_common())
        fallbacks = sum(p["route_reason"].startswith(("model_error", "invalid_json")) for p in proposals)
        note = (f"Rules + agent: {len(proposals)} of {len(candidates)} candidates investigated ({models}), "
                f"{fallbacks} sent to a human by the fallback (model error or invalid JSON twice).")

    md = (f"# Evaluation results\n\n"
          f"Answer key: {(~answer_key.is_decoy).sum()} real issues "
          f"({(answer_key.origin == 'planted').sum()} planted, {(answer_key.origin == 'real').sum()} already in the source data) "
          f"and {answer_key.is_decoy.sum()} decoys. Rules produced {len(candidates)} candidates.\n\n"
          f"{note} Confidence threshold: {config.CONFIDENCE_THRESHOLD}.\n\n" + report(scores) +
          "\n**How to read it.** Recall counts a real issue as found if it is flagged and not dismissed. "
          "A decoy counts as a false positive if it is flagged and not dismissed. Fix accuracy compares the "
          "proposed value with the answer key for items marked recommended (for the rules baseline, every hit "
          "with a concrete suggested value). Escalated counts items left for a human to decide.\n")
    (config.ROOT / "eval_results.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
