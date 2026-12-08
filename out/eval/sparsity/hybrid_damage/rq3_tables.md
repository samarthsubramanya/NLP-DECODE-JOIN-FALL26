# RQ3: damaged data, joins before the LLM (first version of the rules → hybrid)

Complete: spider_stripped, spider_obfuscated, bird_stripped, bird_obfuscated, kaggledbqa_stripped, kaggledbqa_obfuscated, fiben_stripped, fiben_obfuscated, beaver_stripped, beaver_obfuscated. Counts pooled over databases, seed 0. Gold: joins used by the gold SQL.
Accepted F1: joins accepted by statistics. Recall, F1 with uncertain: accepted + joins that would go to the LLM; recall is the most the LLM step could keep.

## Spider + BIRD + KaggleDBQA + FIBEN, stripped (199 gold joins)

| Damage | Accepted F1 | Recall with uncertain | F1 with uncertain | Predicted with uncertain |
|---|---|---|---|---|
| Clean | 0.650 → 0.631 | 0.799 → 0.799 | 0.590 → 0.577 | 340 → 352 |
| 50% of child keys missing | 0.575 → 0.525 | 0.779 → 0.779 | 0.592 → 0.585 | 325 → 331 |
| 90% of child keys missing | 0.365 → 0.313 | 0.673 → 0.688 | 0.586 → 0.589 | 258 → 266 |
| 10% of parent keys missing | 0.046 → 0.498 | 0.040 → 0.754 | 0.045 → 0.570 | 159 → 327 |
| 10% of parent keys are placeholders | 0.136 → 0.498 | 0.126 → 0.754 | 0.140 → 0.573 | 157 → 325 |
| 5% of parent rows duplicated | 0.016 → 0.627 | 0.015 → 0.789 | 0.020 → 0.572 | 106 → 350 |
| 10% of all cells missing | 0.093 → 0.577 | 0.050 → 0.769 | 0.093 → 0.592 | 15 → 318 |
| 30% of all cells missing | 0.000 → 0.085 | 0.000 → 0.633 | 0.000 → 0.555 | 0 → 255 |
| 50% of all cells missing | 0.000 → 0.020 | 0.000 → 0.352 | 0.000 → 0.369 | 0 → 180 |
| 50% of parent rows kept, joins intact | 0.646 → 0.567 | 0.688 → 0.704 | 0.710 → 0.673 | 187 → 217 |
| 70% of rows kept per table | 0.197 → 0.197 | 0.181 → 0.668 | 0.276 → 0.564 | 62 → 273 |
| 50% of rows kept per table | 0.075 → 0.076 | 0.050 → 0.367 | 0.086 → 0.396 | 33 → 170 |
| 30% of rows kept per table | 0.039 → 0.020 | 0.030 → 0.136 | 0.054 → 0.173 | 22 → 114 |
| 50% of rows kept + 30% of cells missing | 0.000 → 0.010 | 0.000 → 0.121 | 0.000 → 0.170 | 0 → 83 |

## Spider + BIRD + KaggleDBQA + FIBEN, obfuscated (199 gold joins)

| Damage | Accepted F1 | Recall with uncertain | F1 with uncertain | Predicted with uncertain |
|---|---|---|---|---|
| Clean | 0.600 → 0.587 | 0.789 → 0.789 | 0.341 → 0.323 | 721 → 773 |
| 50% of child keys missing | 0.567 → 0.529 | 0.769 → 0.794 | 0.362 → 0.352 | 646 → 699 |
| 90% of child keys missing | 0.400 → 0.349 | 0.638 → 0.653 | 0.338 → 0.326 | 553 → 599 |
| 10% of parent keys missing | 0.049 → 0.459 | 0.040 → 0.744 | 0.024 → 0.330 | 469 → 698 |
| 10% of parent keys are placeholders | 0.129 → 0.426 | 0.121 → 0.739 | 0.072 → 0.326 | 464 → 702 |
| 5% of parent rows duplicated | 0.015 → 0.577 | 0.015 → 0.774 | 0.014 → 0.318 | 226 → 769 |
| 10% of all cells missing | 0.085 → 0.527 | 0.045 → 0.754 | 0.085 → 0.445 | 14 → 475 |
| 30% of all cells missing | 0.000 → 0.000 | 0.000 → 0.673 | 0.000 → 0.449 | 0 → 398 |
| 50% of all cells missing | 0.000 → 0.000 | 0.000 → 0.367 | 0.000 → 0.348 | 0 → 221 |
| 50% of parent rows kept, joins intact | 0.620 → 0.575 | 0.673 → 0.693 | 0.644 → 0.573 | 217 → 283 |
| 70% of rows kept per table | 0.169 → 0.170 | 0.146 → 0.638 | 0.206 → 0.408 | 82 → 424 |
| 50% of rows kept per table | 0.065 → 0.065 | 0.045 → 0.347 | 0.072 → 0.305 | 50 → 253 |
| 30% of rows kept per table | 0.038 → 0.020 | 0.030 → 0.116 | 0.050 → 0.130 | 41 → 154 |
| 50% of rows kept + 30% of cells missing | 0.000 → 0.000 | 0.000 → 0.116 | 0.000 → 0.133 | 0 → 148 |

## BEAVER, stripped (99 gold joins)

| Damage | Accepted F1 | Recall with uncertain | F1 with uncertain | Predicted with uncertain |
|---|---|---|---|---|
| Clean | 0.136 → 0.229 | 0.384 → 0.535 | 0.122 → 0.168 | 525 → 532 |
| 50% of child keys missing | 0.100 → 0.169 | 0.374 → 0.455 | 0.120 → 0.148 | 519 → 511 |
| 90% of child keys missing | 0.067 → 0.118 | 0.303 → 0.374 | 0.100 → 0.126 | 500 → 487 |
| 10% of parent keys missing | 0.000 → 0.198 | 0.000 → 0.465 | 0.000 → 0.150 | 281 → 516 |
| 10% of parent keys are placeholders | 0.000 → 0.196 | 0.000 → 0.475 | 0.000 → 0.153 | 281 → 517 |
| 5% of parent rows duplicated | 0.000 → 0.229 | 0.000 → 0.535 | 0.000 → 0.167 | 48 → 535 |
| 10% of all cells missing | 0.000 → 0.174 | 0.000 → 0.525 | 0.000 → 0.167 | 7 → 524 |
| 30% of all cells missing | 0.000 → 0.000 | 0.000 → 0.455 | 0.000 → 0.145 | 0 → 520 |
| 50% of all cells missing | 0.000 → 0.000 | 0.000 → 0.212 | 0.000 → 0.111 | 0 → 281 |
| 50% of parent rows kept, joins intact | 0.185 → 0.279 | 0.323 → 0.323 | 0.209 → 0.181 | 207 → 254 |
| 70% of rows kept per table | 0.011 → 0.019 | 0.051 → 0.535 | 0.044 → 0.169 | 126 → 530 |
| 50% of rows kept per table | 0.000 → 0.000 | 0.020 → 0.313 | 0.030 → 0.137 | 34 → 353 |
| 30% of rows kept per table | 0.000 → 0.000 | 0.020 → 0.141 | 0.032 → 0.105 | 27 → 167 |
| 50% of rows kept + 30% of cells missing | 0.000 → 0.000 | 0.000 → 0.152 | 0.000 → 0.103 | 0 → 192 |

## BEAVER, obfuscated (99 gold joins)

| Damage | Accepted F1 | Recall with uncertain | F1 with uncertain | Predicted with uncertain |
|---|---|---|---|---|
| Clean | 0.098 → 0.163 | 0.273 → 0.394 | 0.077 → 0.095 | 604 → 726 |
| 50% of child keys missing | 0.083 → 0.133 | 0.263 → 0.293 | 0.075 → 0.072 | 591 → 709 |
| 90% of child keys missing | 0.054 → 0.090 | 0.242 → 0.242 | 0.071 → 0.062 | 577 → 679 |
| 10% of parent keys missing | 0.000 → 0.083 | 0.000 → 0.364 | 0.000 → 0.090 | 303 → 703 |
| 10% of parent keys are placeholders | 0.000 → 0.083 | 0.000 → 0.364 | 0.000 → 0.090 | 303 → 703 |
| 5% of parent rows duplicated | 0.000 → 0.171 | 0.000 → 0.394 | 0.000 → 0.095 | 48 → 726 |
| 10% of all cells missing | 0.000 → 0.085 | 0.000 → 0.444 | 0.000 → 0.110 | 7 → 703 |
| 30% of all cells missing | 0.000 → 0.000 | 0.000 → 0.354 | 0.000 → 0.090 | 0 → 679 |
| 50% of all cells missing | 0.000 → 0.000 | 0.000 → 0.152 | 0.000 → 0.065 | 0 → 360 |
| 50% of parent rows kept, joins intact | 0.179 → 0.208 | 0.303 → 0.293 | 0.187 → 0.130 | 222 → 348 |
| 70% of rows kept per table | 0.010 → 0.018 | 0.030 → 0.384 | 0.024 → 0.091 | 156 → 736 |
| 50% of rows kept per table | 0.000 → 0.000 | 0.010 → 0.283 | 0.013 → 0.107 | 54 → 426 |
| 30% of rows kept per table | 0.000 → 0.000 | 0.010 → 0.081 | 0.014 → 0.053 | 45 → 202 |
| 50% of rows kept + 30% of cells missing | 0.000 → 0.000 | 0.000 → 0.091 | 0.000 → 0.056 | 0 → 222 |

## Recall with uncertain joins, per benchmark (first → hybrid)

| Damage | spider_stripped | spider_obfuscated | bird_stripped | bird_obfuscated | kaggledbqa_stripped | kaggledbqa_obfuscated | fiben_stripped | fiben_obfuscated | beaver_stripped | beaver_obfuscated |
|---|---|---|---|---|---|---|---|---|---|---|
| Clean | 0.91 → 0.91 | 0.84 → 0.84 | 0.82 → 0.82 | 0.81 → 0.81 | 0.55 → 0.55 | 0.55 → 0.55 | 0.60 → 0.60 | 0.70 → 0.70 | 0.38 → 0.54 | 0.27 → 0.39 |
| 50% of child keys missing | 0.91 → 0.93 | 0.88 → 0.89 | 0.81 → 0.81 | 0.81 → 0.81 | 0.55 → 0.55 | 0.55 → 0.55 | 0.50 → 0.47 | 0.50 → 0.63 | 0.37 → 0.45 | 0.26 → 0.29 |
| 90% of child keys missing | 0.63 → 0.63 | 0.53 → 0.53 | 0.78 → 0.80 | 0.75 → 0.77 | 0.55 → 0.55 | 0.55 → 0.55 | 0.43 → 0.47 | 0.50 → 0.53 | 0.30 → 0.37 | 0.24 → 0.24 |
| 10% of parent keys missing | 0.05 → 0.77 | 0.05 → 0.70 | 0.01 → 0.81 | 0.01 → 0.80 | 0.09 → 0.55 | 0.09 → 0.55 | 0.10 → 0.60 | 0.10 → 0.70 | 0.00 → 0.46 | 0.00 → 0.36 |
| 10% of parent keys are placeholders | 0.32 → 0.77 | 0.30 → 0.70 | 0.05 → 0.81 | 0.05 → 0.79 | 0.09 → 0.55 | 0.09 → 0.55 | 0.03 → 0.60 | 0.03 → 0.70 | 0.00 → 0.47 | 0.00 → 0.36 |
| 5% of parent rows duplicated | 0.02 → 0.91 | 0.02 → 0.84 | 0.01 → 0.82 | 0.01 → 0.81 | 0.00 → 0.55 | 0.00 → 0.55 | 0.03 → 0.53 | 0.03 → 0.60 | 0.00 → 0.54 | 0.00 → 0.39 |
| 10% of all cells missing | 0.12 → 0.82 | 0.11 → 0.77 | 0.02 → 0.81 | 0.02 → 0.78 | 0.00 → 0.55 | 0.00 → 0.55 | 0.03 → 0.60 | 0.03 → 0.70 | 0.00 → 0.53 | 0.00 → 0.44 |
| 30% of all cells missing | 0.00 → 0.58 | 0.00 → 0.56 | 0.00 → 0.76 | 0.00 → 0.75 | 0.00 → 0.36 | 0.00 → 0.36 | 0.00 → 0.40 | 0.00 → 0.73 | 0.00 → 0.45 | 0.00 → 0.35 |
| 50% of all cells missing | 0.00 → 0.28 | 0.00 → 0.28 | 0.00 → 0.34 | 0.00 → 0.35 | 0.00 → 0.45 | 0.00 → 0.45 | 0.00 → 0.50 | 0.00 → 0.57 | 0.00 → 0.21 | 0.00 → 0.15 |
| 50% of parent rows kept, joins intact | 0.75 → 0.75 | 0.70 → 0.70 | 0.72 → 0.71 | 0.69 → 0.69 | 0.55 → 0.82 | 0.55 → 0.82 | 0.50 → 0.53 | 0.60 → 0.63 | 0.32 → 0.32 | 0.30 → 0.29 |
| 70% of rows kept per table | 0.46 → 0.63 | 0.35 → 0.56 | 0.07 → 0.77 | 0.06 → 0.72 | 0.00 → 0.36 | 0.00 → 0.36 | 0.10 → 0.50 | 0.10 → 0.60 | 0.05 → 0.54 | 0.03 → 0.38 |
| 50% of rows kept per table | 0.09 → 0.30 | 0.09 → 0.25 | 0.03 → 0.45 | 0.02 → 0.43 | 0.00 → 0.36 | 0.00 → 0.36 | 0.07 → 0.23 | 0.07 → 0.27 | 0.02 → 0.31 | 0.01 → 0.28 |
| 30% of rows kept per table | 0.05 → 0.18 | 0.07 → 0.16 | 0.02 → 0.13 | 0.01 → 0.10 | 0.00 → 0.27 | 0.00 → 0.27 | 0.03 → 0.03 | 0.03 → 0.03 | 0.02 → 0.14 | 0.01 → 0.08 |
| 50% of rows kept + 30% of cells missing | 0.00 → 0.16 | 0.00 → 0.16 | 0.00 → 0.12 | 0.00 → 0.11 | 0.00 → 0.27 | 0.00 → 0.27 | 0.00 → 0.00 | 0.00 → 0.00 | 0.00 → 0.15 | 0.00 → 0.09 |
