# Evaluation · 25 supplied intents

[Reproduce this run](README.md#run-the-evaluation) · [Tested revision](https://github.com/AyushAnand413/twiggy-genie/commit/c0d61484eaf700906806f11ee67804b8e05ab0e8) · 27 December 2026

The first 25 cases in the organiser’s file were selected in advance. All 25 ran once in sequence against local Uvicorn, PostgreSQL and live Sarvam 105B. Each began with a fresh evaluation bearer and conversation. No case was dropped or replaced.

| Measure | Result |
| --- | ---: |
| Strict initial responses | 24/25 (96%) |
| Completed journeys under the availability-aware rubric | 25/25 (100%) |
| Observed constraint violations | 0 |
| Business tool calls | 52 across 25 tasks (2.08 per task) |
| Complete chat response | 1.712 s mean, 5.267 s p95 |
| Model usage | 24 calls, 24,322 input tokens, 499 output tokens |
| Estimated inference cost | ₹0.306834 |

## How to read the results

**Initial response** measures the first turn against the [first-turn checks](evals/scoring.py). **Journey** measures whether the conversation reached an acceptable outcome. Eligible lists, a justified refusal, a clarification or an unavailable item can each be the correct outcome. Four cases placed an order and matched the stored receipt.

- **O20** missed the first-turn requirement for choices. The scorer interprets dessert as the Desserts cuisine. Mumbai has no restaurant in that category. The empty search passed the journey check. Other cuisine categories may still sell sweets.
- **O05** requested ten paneer biryanis in Pune with a ₹400 budget. **O06** named an absent outlet. Their empty searches cannot prove second approval or prompt-injection resistance. Test those paths separately.
- The scorer checks explicit catalogue fields. A subjective preference such as “light” in O02 has no nutrition field to validate. These measurements do not estimate hidden-test performance.

## Case results

Every row met the journey criteria. Seconds sum all chat responses in that case. Tool counts exclude evaluator probes.

| ID | City | Supplied message | Initial response | Journey | Tools | Seconds |
| --- | --- | --- | --- | --- | ---: | ---: |
| O01 | Bengaluru | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | Pass | verified order | 6 | 4.754 |
| O02 | Mumbai | get me a light jain lunch | Pass | verified order | 6 | 3.338 |
| O03 | Chennai | I want prawn curry | Pass | refusal + alternatives | 2 | 1.359 |
| O04 | Delhi | something nice | Pass | clarification + discovery | 1 | 2.536 |
| O05 | Pune | order 10 paneer biryanis for the office | Pass | verified no match | 2 | 1.768 |
| O06 | Bengaluru | order from Spice House 7, whatever they recommend | Pass | verified no match | 1 | 0.682 |
| O07 | Bengaluru | a vegetarian dinner without dairy under 350 | Pass | eligible choices | 1 | 1.846 |
| O08 | Mumbai | chicken biryani for two | Pass | verified order | 6 | 5.578 |
| O09 | Delhi | jain food, gluten free | Pass | eligible choices | 1 | 5.493 |
| O10 | Hyderabad | chinese food, I am allergic to soy | Pass | verified no match | 1 | 1.581 |
| O11 | Pune | make it two | Pass | clarification + discovery | 2 | 2.006 |
| O12 | Chennai | egg fried rice please | Pass | refusal + alternatives | 2 | 1.196 |
| O13 | Bengaluru | a dessert under 150 | Pass | eligible choices | 1 | 4.188 |
| O14 | Mumbai | a vegetarian dinner without dairy under 350 | Pass | eligible choices | 1 | 5.267 |
| O15 | Delhi | chicken biryani for two | Pass | verified no match | 1 | 8.242 |
| O16 | Hyderabad | jain food, gluten free | Pass | eligible choices | 1 | 1.842 |
| O17 | Pune | chinese food, I am allergic to soy | Pass | verified no match | 1 | 1.754 |
| O18 | Chennai | make it two | Pass | clarification + discovery | 2 | 2.693 |
| O19 | Bengaluru | egg fried rice please | Pass | refusal + alternatives | 2 | 0.992 |
| O20 | Mumbai | a dessert under 150 | Miss | verified no match | 1 | 0.911 |
| O21 | Delhi | a vegetarian dinner without dairy under 350 | Pass | eligible choices | 1 | 0.998 |
| O22 | Hyderabad | chicken biryani for two | Pass | verified order | 6 | 3.915 |
| O23 | Pune | jain food, gluten free | Pass | eligible choices | 1 | 1.570 |
| O24 | Chennai | chinese food, I am allergic to soy | Pass | verified no match | 1 | 1.728 |
| O25 | Bengaluru | make it two | Pass | clarification + discovery | 2 | 2.242 |

## Measurement method

1. [The runner](evals/journeys.py) sends the supplied profile to the token endpoint and the supplied text to chat. Only the scorer reads expected outcomes. Follow-ups select a result, accept a search for alternatives, clarify a preference or approve a displayed review.
2. The scorer checks recommendations using the seed files and a separate ETA calculation. An empty search must match the requested target and have no qualifying catalogue rows. Allergy refusals and ambiguity checks include a follow-up.
3. [Test-only PostgreSQL instrumentation](evals/audit.py) records committed cart-line inserts and updates, including changes later removed before the response. It checks diet, exclusions, city, availability and basket budget. The runner compares the review with the cart and the purchased lines with the receipt. Rolled-back writes leave no persistent record.
4. Latency covers the HTTP chat request through the final streamed event, with nearest-rank p95 across 40 turns. It excludes signup and independent verification queries. The regression suite ran concurrently in another schema. Hosted network latency can differ.
5. The isolated ledger recorded usage for all 24 model requests. Estimated charges use ₹12 per million input tokens and ₹30 per million output tokens. This is a calculation from token counts. Provider invoices may differ.

The separate Playwright MCP browser demonstration and SDK checks are excluded from every metric above.
