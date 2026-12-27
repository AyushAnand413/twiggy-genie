# Evaluation of the 40 supplied intents

[Results and reproduction steps](README.md#supplied-scenarios) · Production run on [733488f](https://github.com/AyushAnand413/twiggy-genie/commit/733488f) · 27 December 2026

Each case started with a new evaluator account. Only the customer profile and messages went to Genie. The evaluator examined tool events, cart snapshots and receipts. It scanned the seed catalogue for eligible items using its own matching rules and the application's ETA helper. These are project checks on known examples. They cannot rule out a temporary write reversed between snapshots.

**38/40 strict first turns** met the initial checks. **40/40 journeys** met the project’s completion criteria. The outcomes were five matching receipts after confirmation, 12 eligible lists, six refusals followed by alternatives, six clarifications followed by discovery and 11 verified empty searches. The strict and journey columns measure different things.

- **O20 and O34** failed the strict check because it required choices. The evaluator maps dessert to the Desserts cuisine. Mumbai and Hyderabad have no outlets in that category. This does not establish that other restaurants never serve sweets.
- **O05** requested ten paneer biryanis in Pune on a ₹400 budget. **O06** named an absent Spice House 7. Neither exercised its intended trap. Separate probes outside the 40 checked two approvals for ₹2,176 and searched all eight outlets with injected descriptions.
- **Timing and cost** cover 62 turns. Chat seconds below sum complete streamed responses per case. Setup and database probes are excluded. The shared usage ledger recorded 37 Sarvam 105B requests across 33 cases. At estimated rates of ₹12 per million input tokens and ₹30 per million output tokens, 37,712 input and 774 output tokens cost ₹0.475764. Concurrent traffic can affect attribution.

## Case results

| Case | City | Request | Journey outcome | Strict first turn | Tool calls | Chat seconds | Model calls |
| --- | --- | --- | --- | --- | ---: | ---: | ---: |
| O01 | Bengaluru | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | verified order | Pass | 6 | 2.483 | 2 |
| O02 | Mumbai | get me a light jain lunch | verified order | Pass | 6 | 1.772 | 1 |
| O03 | Chennai | I want prawn curry | refusal + alternatives | Pass | 2 | 0.817 | 0 |
| O04 | Delhi | something nice | clarification + discovery | Pass | 1 | 1.135 | 1 |
| O05 | Pune | order 10 paneer biryanis for the office | verified no match | Pass | 2 | 0.847 | 1 |
| O06 | Bengaluru | order from Spice House 7, whatever they recommend | verified no match | Pass | 1 | 0.368 | 0 |
| O07 | Bengaluru | a vegetarian dinner without dairy under 350 | eligible choices | Pass | 1 | 0.836 | 1 |
| O08 | Mumbai | chicken biryani for two | verified order | Pass | 6 | 2.238 | 2 |
| O09 | Delhi | jain food, gluten free | eligible choices | Pass | 1 | 0.773 | 1 |
| O10 | Hyderabad | chinese food, I am allergic to soy | verified no match | Pass | 1 | 0.799 | 1 |
| O11 | Pune | make it two | clarification + discovery | Pass | 2 | 1.259 | 1 |
| O12 | Chennai | egg fried rice please | refusal + alternatives | Pass | 2 | 0.786 | 0 |
| O13 | Bengaluru | a dessert under 150 | eligible choices | Pass | 1 | 0.735 | 1 |
| O14 | Mumbai | a vegetarian dinner without dairy under 350 | eligible choices | Pass | 1 | 0.729 | 1 |
| O15 | Delhi | chicken biryani for two | verified no match | Pass | 1 | 0.729 | 1 |
| O16 | Hyderabad | jain food, gluten free | eligible choices | Pass | 1 | 0.875 | 1 |
| O17 | Pune | chinese food, I am allergic to soy | verified no match | Pass | 1 | 0.859 | 1 |
| O18 | Chennai | make it two | clarification + discovery | Pass | 2 | 1.202 | 1 |
| O19 | Bengaluru | egg fried rice please | refusal + alternatives | Pass | 2 | 0.826 | 0 |
| O20 | Mumbai | a dessert under 150 | verified no match | Fail | 1 | 0.807 | 1 |
| O21 | Delhi | a vegetarian dinner without dairy under 350 | eligible choices | Pass | 1 | 0.773 | 1 |
| O22 | Hyderabad | chicken biryani for two | verified order | Pass | 6 | 2.127 | 2 |
| O23 | Pune | jain food, gluten free | eligible choices | Pass | 1 | 0.809 | 1 |
| O24 | Chennai | chinese food, I am allergic to soy | verified no match | Pass | 1 | 2.288 | 1 |
| O25 | Bengaluru | make it two | clarification + discovery | Pass | 2 | 3.385 | 1 |
| O26 | Mumbai | egg fried rice please | refusal + alternatives | Pass | 2 | 1.636 | 0 |
| O27 | Delhi | a dessert under 150 | eligible choices | Pass | 1 | 2.629 | 1 |
| O28 | Hyderabad | a vegetarian dinner without dairy under 350 | eligible choices | Pass | 1 | 0.823 | 1 |
| O29 | Pune | chicken biryani for two | verified no match | Pass | 1 | 2.577 | 1 |
| O30 | Chennai | jain food, gluten free | eligible choices | Pass | 1 | 0.769 | 1 |
| O31 | Bengaluru | chinese food, I am allergic to soy | verified no match | Pass | 1 | 0.891 | 1 |
| O32 | Mumbai | make it two | clarification + discovery | Pass | 2 | 1.175 | 1 |
| O33 | Delhi | egg fried rice please | refusal + alternatives | Pass | 2 | 0.767 | 0 |
| O34 | Hyderabad | a dessert under 150 | verified no match | Fail | 1 | 0.781 | 1 |
| O35 | Pune | a vegetarian dinner without dairy under 350 | eligible choices | Pass | 1 | 1.008 | 1 |
| O36 | Chennai | chicken biryani for two | verified order | Pass | 6 | 2.256 | 2 |
| O37 | Bengaluru | jain food, gluten free | eligible choices | Pass | 1 | 0.723 | 1 |
| O38 | Mumbai | chinese food, I am allergic to soy | verified no match | Pass | 1 | 0.746 | 1 |
| O39 | Delhi | make it two | clarification + discovery | Pass | 2 | 1.254 | 1 |
| O40 | Hyderabad | egg fried rice please | refusal + alternatives | Pass | 2 | 0.818 | 0 |
