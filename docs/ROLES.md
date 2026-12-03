# Roles

Every member must be able to explain every part of the project for the Q&A. Each PR gets reviewed by someone outside its track for this reason.

| Role | Member | Owns | PRs |
|---|---|---|---|
| A: Lean specification and proofs | _TBD_ | `lean/Aipm/{Types,Allocation,Freshness,Workflow}.lean`, `lean/Aipm/Proofs/` | 4, 5 |
| B: Lean executable and bridge | _TBD_ | `lean/Main.lean`, `lean/Aipm/Json.lean`, `src/aipm/{checker,oracle}.py`, failure injection | 3, 6, 12 |
| C: Data, snapshots and MCP | _TBD_ | `src/aipm/ingest/`, `src/aipm/{snapshot,features}.py`, `src/aipm/mcp_servers/` | 2, 7, 8 |
| D: Model and controller | _TBD_ | `deploy/vllm_qwen.py`, `src/aipm/{llm,controller}.py`, `prompts/` | 9, 10 |
| E: Reports, evaluation and write-up | _TBD_ | `src/aipm/report.py`, `eval/`, final report, video | 1, 11, 12, 13 |

With four members, split role B's work between A (Lean executable) and E (bridge and failure injection).

## Presentation split (Dec 7, 10 minutes)

| Segment | Time | Presenter |
|---|---|---|
| Problem and architecture | 1.5 min | E |
| Data and MCP servers | 1.5 min | C |
| Model, prompts and controller | 2 min | D |
| Lean specification and proofs | 2.5 min | A |
| Live demo: one published day, one injected failure | 1.5 min | B |
| Early results and next steps | 1 min | E |
