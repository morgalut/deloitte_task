# Feasibility and limitations

What each answer can support, what it cannot, and what was left out on purpose.

## The four questions of the assignment

| Question | Answered with public data? | What is missing |
|---|---|---|
| Expansion candidates in New England | Partly. Pressure can be ranked, and the project size that fees could repay can be estimated | Terminal capacity, costs and plans, so feasibility stays open |
| Congestion at LAX and SNA | Yes, as operations: delays and cancellations | Crowding inside terminals is not measured |
| Long-haul share at Anchorage | Yes | There is no official definition of long-haul; 3,000 miles is an assumption, and other cut-offs are shown |
| Unmet demand at SFO | No, only related signals | Trips never booked leave no record; see below |

## Unmet demand

The app reports flights that were scheduled and not flown, how full planes were, and the reported causes of
delays. These describe service that was planned. They do not count travellers who gave up, paid more or used
another airport. Estimating that would need:

- refused slot or gate requests, and runway and terminal capacity at peak hours;
- booking searches, fares and denied boardings;
- traffic that moved to Oakland and San Jose.

The app says this instead of giving an invented number.

## Limits of the data

| Source | Limit |
|---|---|
| BTS T-100 | Counts passengers per flight leg, so a connecting traveller is counted on each leg. Foreign airlines report no scheduled departures, so they are left out of the shortfall |
| BTS On-Time | Domestic flights of the larger US airlines only. Small airports may have few records or none. "Air traffic system" delays mix ordinary weather, runway capacity and traffic volume, and cannot be split |
| FAA forecast | Fiscal years (October to September), not calendar years |
| DataSF | San Francisco only. Past months can be revised |
| SNA legal limits | Read and quoted by hand. SNA's use of its passenger cap is an estimate: departing passengers doubled |

**Coverage:** the six New England states, Alaska and California. Traffic covers 2024 and 2025, delays 2025 only.
The page lists this under "Which data is loaded".

## Limits of the project size scenario

- It covers passenger fees only. Rent, parking, shops and construction cost are not in the loaded data.
- It relies on the FAA forecast for up to 30 years. Such long forecasts are uncertain, which is why three cases are
  shown.
- It takes every extra passenger to depend on the project, and every one to pay the fee. Both are optimistic.

## Limits of the forecast

- It covers SFO only: no other airport here has a long monthly history.
- It predicts passengers served, not demand, and at most 12 months ahead.
- The chosen model had an average error of 5.0% in the backtest, against 5.9% for repeating last year. The model
  was chosen on the same months that measure its error, so the true error is probably somewhat higher.
- New routes, strikes and economic shocks are not anticipated.

## Limits of the app

- A question must fit one of the analyses, and one period within a calendar year.
- The check of the model's wording uses word rules. It can miss a comparison that names no airport.
- Gemini can be overloaded or reach its rate limit. The example questions then still work.
- Voice uses the browser's own features. Where they are missing, the buttons are hidden. Some browsers send speech
  to their own online service.
- There are no user accounts. The live version is a demonstration with public data, not ready for real use.

## Left out on purpose

| Not built | Why |
|---|---|
| Free-form SQL from the model | A wrong query gives a believable wrong answer; fixed query tables replace it |
| Return on investment | No cost or income data; any figure would be invented. The project size that passenger fees could repay is shown instead, as a scenario |
| Simulation of terminals or runways | Needs capacity and schedule data that is not public |
| Reading documents automatically | The few legal limits are safer when quoted and checked by hand |
| More complex forecast models | With this little history, simple models are hard to beat and easier to explain. A median of the models is written and tested, but is not a candidate |
| Live data while answering | Every figure comes from one fixed snapshot, so an answer can be checked later |

## Still open

- SFO runway limits are not loaded: the official page could not be read automatically and needs a check by hand.
- Adding a state needs a small code change and a new load.

## Next steps, by value

1. Capacity data for the top candidates, starting with airport master plans.
2. Monthly passenger history for more airports, so that more forecasts are possible.
3. User accounts and rate limits before wider use.
