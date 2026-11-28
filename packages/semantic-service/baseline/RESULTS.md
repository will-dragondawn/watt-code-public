# Baseline results

One row per configuration, three runs each; `python -m baseline.run --check` recomputes the rows from `results/*.json`.

- passed per run: questions passed out of all. A question passes only when the status is `answered` (or `unanswered` where that is expected), the answer has every expected word and the citations cover every expected fragment.
- seconds: the median over the runs of a run's total time; the questions run one after another.
- tokens and dollars: the mean of a run. The second and third run hit the provider's prompt cache, so this is lower than a cold run; the result files have every run.
- whole file → sections: a question whose id ends in `@sections` reads only the lines its `sections` give; with the question of the same id before the `@` in the same case it is a pair, shown as median seconds and mean dollars, whole file first.

| label | model | passed per run | seconds | input / cached / output tokens | dollars | kept | whole file → sections |
|---|---|---|---|---|---|---|---|
| baseline | deepseek-flash | 29/32, 30/32, 32/32 | 364.9 | 2756214 / 2025038 / 52004 | 0.2939 | baseline: moved code, unchanged | swapped-pylint-7080/release_notes: 15.0s $0.0246 → 9.1s $0.0045; swapped-pylint-7080/prior_work: 17.2s $0.0255 → 7.6s $0.0030 |
| skip-skim | deepseek-flash | 30/32, 32/32, 29/32 | 149.9 | 2351592 / 1578657 / 18566 | 0.2636 | trial 1, no skim when one close read holds everything: kept (fewest passed 29 vs 29, seconds -59%) | swapped-pylint-7080/release_notes: 4.9s $0.0195 → 4.4s $0.0018; swapped-pylint-7080/prior_work: 6.1s $0.0199 → 4.0s $0.0017 |
| source-first | deepseek-flash | 32/32, 32/32, 32/32 | 132.1 | 2335056 / 2162507 / 17281 | 0.0855 | trial 2, text before the question: kept (fewest passed 32 vs 29, seconds -12% and dollars -67% against trial 1) | swapped-pylint-7080/release_notes: 6.8s $0.0023 → 3.5s $0.0018; swapped-pylint-7080/prior_work: 8.4s $0.0022 → 4.8s $0.0021 |
| headroom-0.2 | deepseek-flash | 31/32, 30/32, 32/32 | 238.6 | 2962376 / 2716403 / 48598 | 0.1484 | trial 3, CHUNK_HEADROOM 0.2: not kept (fewest passed 30, seconds +81% against trial 2: large files split and are skimmed again) | swapped-pylint-7080/release_notes: 18.8s $0.0141 → 4.0s $0.0010; swapped-pylint-7080/prior_work: 22.3s $0.0133 → 5.0s $0.0014 |
| headroom-0.1 | deepseek-flash | 31/32, 32/32, 30/32 | 368.4 | 3189265 / 2799258 / 89612 | 0.2413 | trial 3, CHUNK_HEADROOM 0.1: not kept (fewest passed 30, seconds +179% against trial 2) | swapped-pylint-7080/release_notes: 29.2s $0.0260 → 3.7s $0.0010; swapped-pylint-7080/prior_work: 35.7s $0.0289 → 5.4s $0.0013 |
| model-gemini-flash-lite | google/gemini-2.5-flash-lite | 5/32, 5/32, 5/32 | 127.7 | 6954365 / 6672796 / 6677 | 0.0976 | trial 4, google/gemini-2.5-flash-lite through OpenRouter: not usable (5 of 32; citations stay invalid after repair) | swapped-pylint-7080/release_notes: 5.1s $0.0072 → 3.4s $0.0012; swapped-pylint-7080/prior_work: 6.4s $0.0072 → 3.0s $0.0011 |
| model-claude-haiku-5-5 | anthropic/claude-haiku-5.5 | 15/32, 18/32, 20/32 | 159.3 | 3713348 / 0 / 26564 | 0.3846 | trial 4, anthropic/claude-haiku-5.5 through OpenRouter: worse (fewest passed 15; no cache hits, dollars higher) | swapped-pylint-7080/release_notes: 4.2s $0.0344 → 3.2s $0.0016; swapped-pylint-7080/prior_work: 4.6s $0.0259 → 7.1s $0.0032 |
| final | deepseek-flash | 31/32, 32/32, 31/32 | 126.4 | 2335056 / 2328817 / 16808 | 0.0360 | final code (trials 1 and 2 kept) at ba41e59 | swapped-pylint-7080/release_notes: 5.0s $0.0021 → 4.5s $0.0010; swapped-pylint-7080/prior_work: 5.8s $0.0020 → 4.6s $0.0013 |
