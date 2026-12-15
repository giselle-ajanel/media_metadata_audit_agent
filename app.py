"""Review app: a human approves, edits, or rejects each agent proposal.

Run: streamlit run app.py
"""
import json

import pandas as pd
import streamlit as st

import config
import corrections
import rules

st.set_page_config(page_title="Music Metadata Reconciliation Engine", layout="wide")


@st.cache_data
def load_proposals() -> tuple[list[dict], bool]:
    path = config.DATA_DIR / "proposals.jsonl"
    if path.exists():
        return [json.loads(line) for line in path.open()], True
    # No agent run yet: show the rule candidates so the app still works offline.
    return [{**c, "classification": c["type"], "proposed_fix": c["suggested_fix"], "confidence": 0.0,
             "evidence": [], "reasoning": "No agent run yet (rules only).", "tool_log": [],
             "status": "escalated", "route_reason": "rules only"} for c in rules.run()], False


if st.sidebar.button("Reload proposals"):
    load_proposals.clear()
proposals, from_agent = load_proposals()
decided = {e["issue_id"]: e for e in corrections.read_log()}  # latest decision per issue
for p in proposals:
    p["review_status"] = decided[p["issue_id"]]["decision"] if p["issue_id"] in decided else p["status"]

st.title("Music Metadata Reconciliation Engine: review queue")
if not from_agent:
    st.info("Showing rule candidates only. Run `python agent.py` for agent proposals.")

statuses = ["recommended", "escalated", "approved", "edited", "rejected"]
counts = pd.Series([p["review_status"] for p in proposals]).value_counts()
st.caption("  ·  ".join(f"{s}: {counts.get(s, 0)}" for s in statuses))
chosen = st.sidebar.multiselect("Status", statuses, default=["recommended", "escalated"])
types = sorted({p["classification"] for p in proposals})
chosen_types = st.sidebar.multiselect("Classification", types, default=types)
queue = sorted((p for p in proposals if p["review_status"] in chosen and p["classification"] in chosen_types),
               key=lambda p: -p["confidence"])
st.sidebar.write(f"{len(queue)} items")

for p in queue:
    header = (f"{p['issue_id']} · {p['classification']} · {p['entity']} · {p['field']} · "
              f"conf {p['confidence']:.2f} · {p['review_status']}")
    with st.expander(header):
        a, b = st.columns(2)
        a.markdown("**System A (Catalog)**")
        a.code(p["value_a"] or "(blank)")
        b.markdown("**System B (Asset Management)**")
        b.code(p["value_b"] or "(blank)")

        st.markdown(f"**Agent proposal:** `{p['proposed_fix']}`  ·  routed {p['status']}: {p['route_reason']}")
        st.markdown(f"**Rules fired:** {', '.join(p['rules'])}"
                    + ("  ·  policy (authoritative)" if p["authoritative"] else ""))
        if p["reasoning"]:
            st.markdown(f"**Reasoning:** {p['reasoning']}")
        if p["evidence"]:
            st.table(pd.DataFrame(p["evidence"]))
        if p["tool_log"]:
            st.caption("Tools called: " + "; ".join(f"{t['tool']}({', '.join(map(str, t['args'].values()))})"
                                                     for t in p["tool_log"]))

        if p["issue_id"] in decided:
            st.success(f"Decided: {decided[p['issue_id']]}")
            continue
        key = p["issue_id"]
        value = st.text_input("Value to write (edit to change it)", p["proposed_fix"], key=f"v{key}")
        note = st.text_input("Reviewer note", key=f"n{key}")
        c1, c2, c3 = st.columns(3)
        if c1.button("Approve", key=f"a{key}", disabled=p["proposed_fix"] == "needs_human",
                     help="Writes the agent's value to system_b_corrected.csv"):
            corrections.record_decision(p, "approved", p["proposed_fix"], note)
            st.rerun()
        if c2.button("Approve edit", key=f"e{key}", disabled=value == p["proposed_fix"],
                     help="Writes your edited value instead"):
            corrections.record_decision(p, "edited", value, note)
            st.rerun()
        if c3.button("Reject", key=f"r{key}", help="Logs the decision; writes nothing"):
            corrections.record_decision(p, "rejected", "", note)
            st.rerun()
