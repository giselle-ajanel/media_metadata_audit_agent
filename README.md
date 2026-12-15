# Music Metadata Reconciliation Engine

![Music Metadata Reconciliation Engine thumbnail](assets/thumbnail.jpg)

An MVP of an agentic workflow that finds and reconciles metadata disagreements between two systems of record, with a human approving every change.

## The problem

Media companies keep the same entities (titles, artists, bands) in several systems: a catalog, an asset management system, a rights database. Over time those copies drift apart. Names get spelled differently, years and genres disagree, fields go blank, and records point to things that no longer exist. Fixing this by hand is slow. Letting an AI fix it on its own is risky.

This project shows a middle path:

1. **Deterministic rules** find candidate issues cheaply and repeatably.
2. **An agent** investigates each one with read-only tools and proposes a fix, with a confidence score and the evidence behind it.
3. **A human** approves, edits, or rejects every proposal. Only approved fixes are written, and every decision is logged.
4. **An eval** measures how well the whole thing worked against a known answer key.

The data is a music dataset (1,142 rows, 1,028 artists, 210 bands) from my earlier [Music Discovery Agent](https://github.com/giselle-ajanel/music_discovery_agent) project, split into two systems:

- **System A, "Catalog"**: the system of record. One row per band (band, genre, formed_year) and one row per membership (artist, band, role, connection_type).
- **System B, "Asset Management"**: a copy of System A with 60 planted errors.

![Review queue: the agent dismisses a lookalike-name decoy with evidence, and a human makes the call](docs/review_app.png)

*The review app: the agent explains why "Family" and "The Family" are two different real bands; the reviewer approves, edits, or rejects.*

## Architecture

```mermaid
flowchart LR
    CSV[(music CSV)] --> MD[make_data.py<br/>seeded]
    MD --> A[(System A<br/>Catalog)]
    MD --> B[(System B<br/>Asset Mgmt)]
    MD --> K[(answer_key.csv)]
    A --> R[rules.py<br/>exact, fuzzy, policy]
    B --> R
    R -->|candidate issues| AG[agent.py<br/>LangGraph + Gemini]
    T[tools.py<br/>read-only] <--> AG
    A -.-> T
    B -.-> T
    AG -->|proposal + confidence + evidence| RT{routing in code}
    RT -->|confidence >= 0.85| REC[recommended]
    RT -->|lower, needs_human,<br/>or fallback| ESC[escalated]
    REC --> UI[app.py<br/>Streamlit review]
    ESC --> UI
    UI -->|approve / edit| COR[(system_b_corrected.csv)]
    UI -->|every decision| LOG[(audit_log.jsonl)]
    K --> EV[eval.py]
    R --> EV
    AG --> EV
    EV --> RES[eval_results.md]
```

Inside the agent, LangGraph runs a small loop:

```mermaid
flowchart LR
    I[investigate<br/>model picks tools] -->|tool calls| T[run_tools]
    T -->|steps left| I
    T -->|step limit| D
    I -->|done| D[decide<br/>strict JSON, Pydantic]
    I -->|model error twice| R
    D -->|valid, or invalid twice| R[route<br/>policy guard + threshold]
```

## What gets planted

| Type | Planted | Examples |
|---|---|---|
| duplicate | 12 | "Dark Tranquillity" vs "The Dark Tranquillity", "Almah" vs "ALMAH", extra spaces, a swapped letter |
| conflict | 12 | formed_year off by 1 to 5 years, a different genre |
| missing | 12 | blank genre or formed_year |
| orphan | 12 | a membership for an artist or band that exists nowhere in the Catalog |
| policy_violation | 12 | formed_year 2099 or 1850, connection_type "Guest" or "Memeber" |

The answer key also labels **41 real issues already in the source data**:

- 33 missing values (13 bands with genre "Unknown", 20 with no formed year)
- 5 bands whose source rows disagree with each other (The Clash is listed as Reggae in 4 rows and Punk Rock in 2; Foo Fighters as 1995 in 6 rows and 1994 in 1). The Catalog keeps the most common value, the Asset system took the other one, and the right answer is a human decision.
- 1 real duplicate ("Albert Hammond Jr" and "Albert Hammond, Jr.")
- 2 same-name collisions: two different musicians named Mick Jones (The Clash vs Foreigner) and two different bands named Nirvana (the 1987 US band and the 1960s UK band), merged into one record each.

And **20 decoys** that look suspicious but are correct, to measure false positives:

- real bands with lookalike names: Family / The Family (Prince's 1984 funk band), New Order / The New Order (Ron Asheton's 1975 band), Passenger / Passengers (U2 and Brian Eno), Ride / The Rides
- different people with similar names: John Bonham / Jason Bonham, Alice Cooper / Calico Cooper, Gary Wallis / Larry Wallis, and others
- real bands formed before 1950, such as The Carter Family (1927)
- long careers that look like name collisions, such as John Paul Jones (Led Zeppelin 1968, Them Crooked Vultures 2009)

## How to run it

Python 3.11.

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python make_data.py          # build System A, System B, and the answer key (seed 42)
python rules.py              # optional: write the rule candidates to data/candidates.csv
python eval.py --no-llm      # rules-only baseline, offline and free

cp .env.example .env         # then add your GEMINI_API_KEY
python agent.py              # investigate every candidate (resumes if interrupted)
python eval.py               # rules only vs rules plus agent
streamlit run app.py         # review queue

pytest                       # 54 tests, all LLM and AWS calls mocked
```

`agent.py --limit 5` runs a few issues; `agent.py --fresh` starts over. On a free Gemini key, `REQUEST_DELAY_SECONDS` in `config.py` paces requests, per-minute rate limits wait and retry, and a used-up daily quota stops the run so the next run resumes where it stopped.

## Running it on AWS

The same agent also runs as a nightly job on AWS, so new issues get investigated without anyone starting a run.

```mermaid
flowchart LR
    SCH[EventBridge Scheduler<br/>2 AM Pacific] --> L[Lambda<br/>container image]
    S3D[(S3: System A + B)] --> L
    SSM[(Parameter Store<br/>Gemini key)] --> L
    L -->|proposals| DP[(DynamoDB<br/>proposals)]
    L -->|run report| S3R[(S3: reports/)]
    API[API Gateway] -->|GET /issues, public| L
    API -->|POST /decisions, IAM-signed| L
    L -->|append only| DA[(DynamoDB<br/>audit log)]
```

- **Nightly batches.** Each run checks every record with the rules, then the agent investigates the next 10 issues it hasn't seen (`batch_size`), which keeps a free Gemini key under its daily quota. A run that hits the quota or nears Lambda's 15-minute limit stops cleanly, and the next night picks up where it left off. Each run writes a report to `reports/latest.json`.
- **The audit log can only grow.** Reviewer decisions go to `POST /decisions`, which needs AWS-signed requests. The Lambda reads the agent's proposal from DynamoDB rather than trusting the request, refuses edits that break policy, and writes with a condition that never overwrites an entry. Its IAM role can add audit entries but has no permission to update or delete them, and the table has point-in-time recovery.
- **Least privilege and no secrets in code.** The function reads only `data/` and writes only `reports/` in S3. The Gemini key lives in Parameter Store as an encrypted SecureString, written by the deploy script and kept out of Terraform state. The answer key never leaves the laptop.
- **Infrastructure as code.** Everything is in `cloud/terraform/` and `terraform destroy` removes it.

```bash
aws login --profile media-audit --region us-east-2   # once; opens AWS sign-in in the browser
./cloud/deploy.sh                                    # build, push, and apply (needs Docker running)

python cloud/client.py audit --batch 3               # run an audit now
python cloud/client.py report                        # latest run report
python cloud/client.py issues --status escalated     # what's waiting for a person
python cloud/client.py decide C012 approved --note "matches catalog"
python cloud/client.py log                           # every recorded decision

./cloud/deploy.sh destroy                            # remove everything
```

At this size it costs well under a dollar a month: Lambda, DynamoDB, API Gateway, and S3 stay in the free tier, and the container image in ECR is a few cents.

## Results

Answer key: 101 real issues (60 planted, 41 already in the source data) and 20 decoys. Rules produced 120 candidates.

Rules + agent: 120 of 120 candidates investigated (120 by `gemini-3.1-flash-lite`), 0 sent to a human by the fallback (model error or invalid JSON twice). Confidence threshold: 0.85.

| Metric | Rules only | Rules + agent |
|---|---|---|
| Recall: duplicate | 13/13 (100%) | 13/13 (100%) |
| Recall: conflict | 17/17 (100%) | 17/17 (100%) |
| Recall: missing | 45/45 (100%) | 45/45 (100%) |
| Recall: orphan | 12/12 (100%) | 12/12 (100%) |
| Recall: policy_violation | 12/12 (100%) | 12/12 (100%) |
| Recall: suspected_collision | 1/2 (50%) | 1/2 (50%) |
| **Recall: all real issues** | **100/101 (99%)** | **100/101 (99%)** |
| False positives on decoys (lower is better) | 20/20 (100%) | 3/20 (15%) |
| Fix accuracy on recommended items | 60/65 (92%) | 78/78 (100%) |
| Type accuracy on detected issues | 100/100 (100%) | 100/100 (100%) |
| Escalated to a human | 55/120 (46%) | 42/120 (35%) |
| Flags not in the answer key | 0 | 0 |

**How to read it.** Recall counts a real issue as found if it is flagged and not dismissed. A decoy counts as a false positive if it is flagged and not dismissed. Fix accuracy compares the proposed value with the answer key for items marked recommended (for the rules baseline, every hit with a concrete suggested value). Escalated counts items left for a human to decide.

What this shows:

- **The agent's value is in cutting false alarms, not finding more issues.** Both columns catch 100 of 101 real issues. Rules alone send all 20 decoys to a reviewer; with the agent, 17 are correctly dismissed with evidence, and fewer items need a human (35% vs 46%).
- **Every recommended fix was right** (78 of 78, including the 17 dismissed decoys), and issue types are labeled correctly 100 of 100 times.
- **The guardrails did their job.** The 5 bands whose own sources disagree went to a human instead of getting a confident wrong fix, and so did every name-collision question (see below).
- **The 3 remaining decoy "false positives" are a deliberate trade.** They are long-career artists (John Paul Jones, Steve Morse, Maciej Starosta). The agent correctly leaned "false alarm" on all three, but a code rule sends every name-collision question to a human, because the agent also cleared the real Mick Jones collision at confidence 1.00. Three extra reviews is the price of never auto-approving a wrong identity merge.
- **Confidence is not a useful signal yet.** The model reported 1.00 on almost everything, even with a confidence rubric in the prompt, so the routing leans on code rules more than on the threshold. See Limitations.

**How the agent improved between runs.** The first full run (two models, before the later fixes) dismissed 19 of 20 decoys, labeled 92% of issue types correctly, and escalated 34%. The changes after it: definitions for each issue type in the prompt, an explanation of lookalike-name pairs, and code checks that block invented values, allow "remove" only on orphans, and send name collisions to a human. The collision rule changes routing only, so it was applied to the stored model answers without calling the model again.

## Design decisions

**Deterministic rules where the answer is a fact.** Required fields, the valid year range (1900 to the current year), allowed connection types, and name matching (exact, then normalized, then rapidfuzz above 85) are code. They are fast, free, explainable, and give the same answer every time. Policy hits are marked *authoritative*: the agent can explain them but cannot dismiss them, and code (not the model) enforces that. If the agent proposes a value that breaks a policy (for example a year of 2098), code replaces it with `needs_human`. The prompt tells the model never to invent values, and code checks it: a proposed value that doesn't appear in either system or in any tool result is also replaced with `needs_human`.

**The agent where judgment is needed.** Rules are good at saying "these two values differ" and bad at saying "these are two different real bands". The agent's job is to look at the evidence (both systems, the Catalog's source rows, similar names, the policy text) and decide what kind of issue it is, whether it is a false alarm, and what the fix should be. It has four read-only tools and no way to write data. Its answer must be strict JSON that passes a Pydantic schema, or it is retried once and then sent to a human with the reason.

**Code decides the route, not the model.** The model reports a confidence, but the routing is deterministic: `needs_human`, any policy override, or confidence below 0.85 goes to the escalated queue; everything else is recommended. Changing the threshold is one line in `config.py`.

**When the model was overconfident, the decision moved into code.** In the first full run, the agent saw that the Catalog's own source rows disagreed (The Clash listed as both Reggae and Punk Rock) and still recommended the Catalog value with confidence 1.0, five times out of five. Prompting can't guarantee that won't happen again, so now a routing rule does: if the Catalog's sources disagree on a field, the issue always goes to a human. The same happened with identity: the agent cleared the real Mick Jones collision (two different musicians under one name) at confidence 1.0, reasoning that the catalog "confirms" they are one person, which a catalog can't do. Now every name-collision question goes to a human, whatever the agent says.

**A human decides every change.** Even recommended items need a click. The reviewer sees both systems side by side, the agent's evidence and reasoning, and the tools it called. Approve writes the agent's value, Approve edit writes the reviewer's value, Reject writes nothing. Only `corrections.py` writes data, only to `system_b_corrected.csv`, and only after a decision. Every decision is appended to `audit_log.jsonl` with the value before and after.

**The answer key is walled off.** The agent's tools load only the two systems and the Catalog's source provenance. A test checks that the tools never touch `answer_key.csv` and never change a file.

## Limitations

- **The rules know the error types.** I wrote the generator and the rules, so rule recall on planted errors is close to perfect by construction. Real data drifts in ways nobody planned for; the eval measures the pipeline on known error shapes, not on unknown ones.
- **One collision is invisible.** The two Nirvanas share members' records with nothing structural to separate them, so no rule flags them and the agent never sees them. Catching that needs an external reference source (MusicBrainz, Wikidata IDs), which is out of scope for an MVP.
- **Confidence is self-reported.** The model's confidence is not calibrated: it said 1.00 on nearly every item, even with a rubric in the prompt, so the 0.85 threshold rarely did any work. A production version would calibrate the threshold on reviewer decisions from the audit log.
- **Small, synthetic, free-tier.** 121 labeled items and one run of one model (`gemini-3.1-flash-lite` on a free key) is a demonstration, not a benchmark, and results can vary between runs. A free key's daily quota means a full run can take two days; `agent.py` stops cleanly and resumes.
- **Background knowledge.** The model knows a lot about famous bands. That helps on decoys but means it could be less useful on obscure catalog entries.
- **No concurrency or auth in the review app.** It is a single-reviewer local tool. The AWS version records decisions through a signed API instead, but the Streamlit app still writes its own local log.

## Files

| File | What it does |
|---|---|
| `config.py` | Seed, thresholds, policy values, model name |
| `make_data.py` | Builds both systems and the answer key from the CSV |
| `rules.py` | Deterministic checks; produces candidate issues |
| `tools.py` | The agent's four read-only tools |
| `agent.py` | LangGraph agent, Pydantic schema, fallback, routing |
| `corrections.py` | Applies approved fixes and appends to the audit log |
| `app.py` | Streamlit review queue |
| `eval.py` | Scores rules only and rules plus agent; writes `eval_results.md` |
| `cloud/handler.py` | Lambda entry point: nightly audit, issue list, append-only decisions |
| `cloud/terraform/` | S3, DynamoDB, ECR, Lambda, EventBridge Scheduler, API Gateway, IAM |
| `cloud/deploy.sh` | Stores the Gemini key, builds and pushes the image, applies Terraform |
| `cloud/client.py` | Command line for the deployed version (signed requests) |
| `tests/` | Data generation, rules, agent (mocked), corrections, Lambda handler (mocked) |
