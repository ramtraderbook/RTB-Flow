# V8: is the "flow response" family (F2 of V7) real or luck? Fixed before computing.
Owner request, verbatim: «Quiero que sigas probando arreglos a lo que ya tenemos [...] intentemos mejorar un poco más.»

Honest starting point. V7 verdict was NO IMPROVEMENT: F2 failed the selection rule on 2021-2023 (p 0.557, annual return above base in 1 of 3 years). It is examined again only because of what was SEEN afterwards: window A (2021-2023, no DOM) Sharpe 1.567 versus 1.516 and drawdown 10.0% versus 16.1%; window B (2024-2026, frozen base_dom) 25.66%/yr versus 19.32%, Sharpe 1.711 versus 1.316, drawdown 18.6% versus 26.3%, 2025-04..2026-07 -0.04%/yr versus -8.82%. This is therefore a post-hoc test of the best of three families on years already used. Even a full pass makes F2 a candidate, never a proven improvement; only new data can do that.

Object: F2 exactly as in V7, bases A and B exactly as in V7, everything else frozen.
- R1 LUCK. 100 circular time shifts (>= 30 days) of the 12 F2 columns moved together, the same shift used on A and B, one tree seed for real and fakes. Statistic: mean of the Sharpe gain over base on A and on B. One-sided p <= 0.033 (0.10 divided by three families).
- R2 NEARBY VERSIONS, 5 seeds, each on A and B: AGREE window 15 d and 60 d; AGREE horizon 12 h and 48 h (delta window and following return both); response slope windows 72/336 h and 336/1440 h; only the six AGREE products plus AGREE; only the slopes and their three products. Pass: at least 6 of 8 have a positive mean Sharpe gain, and at least 6 of 8 lose less than base in 2025-04..2026-07.
- R3 NOT ONE TRADE. After zeroing the 5 best episodes, the annual return is above base (treated the same way) on A and on B.
- R4 STALE INPUT. F2 delayed by 1 h and by 24 h, 5 seeds: the mean Sharpe gain stays positive with 1 h (an information leak would die at once; a slow signal survives). 24 h is descriptive.
- R5 SMALLER FALLS. Maximum drawdown below base on A and on B, and at equal volatility too.
Verdict: V2 CANDIDATE = all five. WEAK = R1 and two more. Otherwise LUCK CANNOT BE EXCLUDED.
If V2 CANDIDATE: independent verification, then it may run beside v1 on new data with the owner's approval. v1 is not replaced.
Descriptive: p for A and B separately and for drawdown; double cost; group contributions per period with F2 as its own group; correlation of profits with v1; year table.
One run. No tuning.
