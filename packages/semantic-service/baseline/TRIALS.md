# Trials that have no row in RESULTS.md

- **CHUNK_HEADROOM 0.6 and 0.4** (trial 3): not run. With the default model's
  window every sample is chunked exactly as at 0.8 (computed from the sample
  sizes), so a run would only measure noise. 0.2 and 0.1, where the large files
  split, have rows.
- **openai/gpt-5-nano through OpenRouter** (trial 4): no complete run.
  - With the provider's default reasoning a question took 80 to 170 seconds and
    none of the first 11 was answered: the reasoning used up the output limit
    and the structured reply was cut off, then retried.
  - With `extra_body = { reasoning = { effort = "minimal" } }` one case of four
    questions took 1 to 3 seconds a question and passed 1 of 4.
  - With `effort = "low"` the run was stopped by the owner after 82 of 96
    questions, 27 of them passed; it was also several times slower than the
    default model.
- **Gemini Flash-Lite** was run as `google/gemini-2.5-flash-lite`; the newer
  `google/gemini-3.5-flash-lite` costs more per output token than the default
  model and was not tried.
  Its row was judged before the judge took the service's status: one of its
  five passes a run (`v2-benchmark/approver`) is a read that failed, which the
  judge now counts as failed. The row was not run again.

All trial models were called through OpenRouter's OpenAI-compatible API with one
key, not through each provider's own API.
