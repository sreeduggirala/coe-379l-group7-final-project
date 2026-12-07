Now give your final answer as a single JSON object matching the schema:
- "as_of": "$as_of"
- "weights": a list of {"asset", "bps"} with integer bps (cash is the unallocated remainder). Hold at most 10 assets and list each one exactly once. Add the bps up before you answer: the total must be at most 10000
- "rationale": in under 300 words, first describe the market landscape in one or two sentences. Then write one sentence for each asset in "weights", in the same order, that starts with the asset and its weight as a percent (for example "XLV at 12%:"), names the evidence behind it, and says why it gets more or less than the asset listed before it. End with one sentence on why you leave the remainder as cash. Cash belongs only in this sentence: never put CASH in "weights"
- "evidence": 3 to 12 items of {"input_id", "claim"}, citing only input_ids returned by the tools
