Now give your final answer as a single JSON object matching the schema:
- "as_of": "$as_of"
- "weights": a list of {"asset", "bps"} with integer bps (cash is the unallocated remainder)
- "rationale": the market landscape and why these weights, in under 200 words
- "evidence": 3 to 12 items of {"input_id", "claim"}, citing only input_ids returned by the tools
