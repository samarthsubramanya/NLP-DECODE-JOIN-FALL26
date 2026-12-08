# RQ1 ablation (hybrid rules, clean data)

Descriptions only: stage 3 descriptions, no joins, no refinement. Joins rows: no descriptions. Full pipeline: LLM-approved joins and refined descriptions.
JoinGR alone is from the README (bge, dense search); it was not re-scored here.

## Table PR@15, bge, merged

| Graph | bird str | bird obf | fiben str | fiben obf | beaver str | beaver obf | spider str | spider obf | kaggledbqa str | kaggledbqa obf |
|---|---|---|---|---|---|---|---|---|---|---|
| JoinGR alone | 0.949 | 0.893 | 0.053 | 0.027 | 0.308 | 0.158 | 0.998 | 0.996 | 1.000 | 1.000 |
| Descriptions only | 0.962 | 0.962 | 0.113 | 0.090 | 0.392 | 0.383 | 1.000 | 1.000 | 1.000 | 1.000 |
| Accepted joins | 0.977 | 0.970 | 0.307 | 0.360 | 0.308 | 0.242 | 1.000 | 0.989 | 1.000 | 1.000 |
| Accepted + all uncertain joins | 0.984 | 0.974 | 0.800 | 0.433 | 0.383 | 0.242 | 1.000 | 1.000 | 1.000 | 1.000 |
| Joins after LLM review | 0.990 | 0.974 | 0.797 | 0.360 | 0.383 | 0.367 | 1.000 | 1.000 | 1.000 | 1.000 |
| Full pipeline (joins + descriptions) | 0.989 | 0.986 | 0.763 | 0.673 | 0.392 | 0.400 | 1.000 | 1.000 | 1.000 | 1.000 |

## Table PR@15, MiniLM, merged

| Graph | bird str | bird obf | fiben str | fiben obf | beaver str | beaver obf | spider str | spider obf | kaggledbqa str | kaggledbqa obf |
|---|---|---|---|---|---|---|---|---|---|---|
| Descriptions only | 0.945 | 0.954 | 0.173 | 0.333 | 0.358 | 0.400 | 0.998 | 0.998 | 1.000 | 1.000 |
| Accepted joins | 0.962 | 0.934 | 0.107 | 0.430 | 0.250 | 0.125 | 0.989 | 0.961 | 1.000 | 0.977 |
| Accepted + all uncertain joins | 0.962 | 0.929 | 0.690 | 0.430 | 0.325 | 0.292 | 1.000 | 0.972 | 1.000 | 0.977 |
| Joins after LLM review | 0.974 | 0.944 | 0.677 | 0.430 | 0.317 | 0.292 | 1.000 | 0.974 | 1.000 | 0.977 |
| Full pipeline (joins + descriptions) | 0.985 | 0.984 | 0.840 | 0.643 | 0.350 | 0.425 | 0.998 | 1.000 | 1.000 | 1.000 |

## Table PR@15, bge, graph walk

| Graph | bird str | bird obf | fiben str | fiben obf | beaver str | beaver obf | spider str | spider obf | kaggledbqa str | kaggledbqa obf |
|---|---|---|---|---|---|---|---|---|---|---|
| Descriptions only | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 |
| Accepted joins | 0.703 | 0.692 | 0.083 | 0.373 | 0.117 | 0.117 | 0.730 | 0.845 | 0.864 | 1.000 |
| Accepted + all uncertain joins | 0.983 | 0.977 | 0.737 | 0.350 | 0.367 | 0.258 | 0.983 | 0.943 | 1.000 | 1.000 |
| Joins after LLM review | 0.954 | 0.947 | 0.737 | 0.370 | 0.375 | 0.325 | 0.983 | 0.908 | 1.000 | 1.000 |
| Full pipeline (joins + descriptions) | 0.952 | 0.954 | 0.737 | 0.733 | 0.350 | 0.358 | 0.983 | 0.908 | 1.000 | 1.000 |

## Column PR@15, bge, merged

| Graph | bird str | bird obf | fiben str | fiben obf | beaver str | beaver obf | spider str | spider obf | kaggledbqa str | kaggledbqa obf |
|---|---|---|---|---|---|---|---|---|---|---|
| Descriptions only | 0.249 | 0.202 | 0.013 | 0.013 | 0.008 | 0.008 | 0.773 | 0.723 | 0.614 | 0.341 |
| Accepted joins | 0.189 | 0.121 | 0.007 | 0.013 | 0.017 | 0.000 | 0.693 | 0.573 | 0.500 | 0.477 |
| Accepted + all uncertain joins | 0.186 | 0.120 | 0.010 | 0.020 | 0.017 | 0.000 | 0.695 | 0.584 | 0.523 | 0.500 |
| Joins after LLM review | 0.189 | 0.120 | 0.010 | 0.020 | 0.017 | 0.000 | 0.695 | 0.588 | 0.500 | 0.477 |
| Full pipeline (joins + descriptions) | 0.243 | 0.202 | 0.020 | 0.027 | 0.008 | 0.008 | 0.782 | 0.734 | 0.614 | 0.341 |

## Join edges in the graph

| Graph | bird_stripped | bird_obfuscated | fiben_stripped | fiben_obfuscated | beaver_stripped | beaver_obfuscated | spider_stripped | spider_obfuscated | kaggledbqa_stripped | kaggledbqa_obfuscated |
|---|---|---|---|---|---|---|---|---|---|---|
| Accepted joins | 66 | 80 | 14 | 27 | 93 | 122 | 53 | 71 | 7 | 8 |
| Accepted + all uncertain joins | 197 | 572 | 29 | 57 | 532 | 726 | 112 | 129 | 14 | 15 |
| Joins after LLM review | 118 | 141 | 27 | 31 | 412 | 489 | 72 | 88 | 8 | 9 |
| Full pipeline (joins + descriptions) | 118 | 141 | 27 | 31 | 412 | 489 | 72 | 88 | 8 | 9 |
