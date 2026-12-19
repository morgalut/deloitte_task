# Scoring policy: airport screening and project size

How the app answers "Which airports in New England are strong candidates for terminal expansion?", and what the
score can and cannot support. The code is in `domain/scoring.py` and `application/rank_airports.py`.

## What the score means

It measures **pressure**: growth, full planes and delays. A high score is a reason to look closer. It is not a
finding that a terminal is too small, that expansion is possible or that it would pay off. No public source used
here measures terminal capacity, so the app reports expansion feasibility as "Insufficient data" for every
airport.

## Who is scored

1. All airports of the chosen region with traffic in the loaded data: New England by default, or California, Alaska,
   another loaded state, or all loaded states.
2. At least **10,000 departing passengers** in the year, the FAA's level for a primary airport.
3. All four indicators must be available. Otherwise the airport gets no score and is listed with the reason.

The delay indicator also needs delay records for **at least half** of the airport's departures. Those records
come from the larger US airlines only. At Nantucket they cover 15.5% of departures, too few to describe the airport.

## The four indicators (`screen-v1`)

| Indicator | Weight | 0 points at or below | 100 points at or above | Source |
|---|---:|---:|---:|---|
| Passenger growth on the previous year | 25% | 0% | 15% | BTS T-100 |
| Seats filled | 25% | 70% | 95% | BTS T-100 |
| FAA forecast growth per year, next 5 years | 25% | 0% | 6% | FAA Terminal Area Forecast |
| Departures delayed 15 minutes or more | 25% | 10% | 35% | BTS On-Time |

```text
points = 100 * (value - low) / (high - low), kept between 0 and 100
score  = sum of weight * points
```

**The bounds and weights are engineering assumptions**, fixed before looking at the ranking. They are not
industry standards. Equal weights were used because no evidence here supports favouring one indicator. A change
should get a new version name, so that old and new scores are not mixed.

### Example: Bangor (BGR), 2025

| Indicator | Value | Points out of 100 | Adds to the score |
|---|---:|---:|---:|
| Passenger growth | 16.8% | 100 (capped) | 25.0 |
| Seats filled | 80.2% | 40.7 | 10.2 |
| FAA forecast growth | 3.7% | 61.4 | 15.3 |
| Departures delayed | 20.9% | 43.8 | 10.9 |
| **Score** | | | **61.5** |

## Missing values

A missing indicator is never counted as zero, and its weight is never shared among the others. Both would produce
a score that looks comparable and is not. A separate ranking with growth and seats filled, 50% each
(`screen-v1-reduced`), covers every eligible airport. The two scores must not be compared with each other.

## Result for 2025, and how stable it is

"Rank range" is the best and worst place when each indicator in turn gets double weight.

| Rank | Airport | Score | Rank range |
|---:|---|---:|---|
| 1 | Bangor (BGR) | 61.5 | 1 |
| 2 | Burlington (BTV) | 43.6 | 2-4 |
| 3 | Portsmouth (PSM) | 41.7 | 2-7 |
| 4 | Manchester (MHT) | 39.5 | 3-7 |
| 5 | Portland (PWM) | 38.8 | 3-7 |
| 6 | Providence (PVD) | 38.7 | 4-6 |
| 7 | Boston (BOS) | 34.4 | 4-7 |
| 8 | Hartford (BDL) | 25.1 | 8-9 |
| 9 | Worcester (ORH) | 19.9 | 8-9 |
| 10 | Presque Isle (PQI) | 0.0 | 10 |

How to read it:

- **Bangor stays first** under every weighting tested.
- **Places 2 to 7 are close together.** They lie within ten points and change order with the weights, so they are
  better read as one group than as a ranking.
- **Portsmouth** is small (82,727 passengers) and grew 47% from a low base, which a single new route can cause.
  Its FAA forecast shows no growth.
- **New Haven (HVN)** is third in the two-indicator ranking and grew 25%, but has no delay records. It deserves a
  look although it has no full score.
- **Boston** has by far the most passengers and the highest delay rate of the ten, but did not grow in 2025. The
  score looks at rates, not size, so it does not say where most travellers would benefit.

## Project size that extra passenger fees could repay (`fee-v1`)

The assignment asks where renovation would be most profitable. Public data has no construction cost or airport
income, so the app answers a narrower question: **how large a project could the fees of additional passengers
repay?** An analyst can compare that amount with a real cost estimate. It is a scenario and not part of the score.

```text
extra(year)  = max(0, FAA forecast(year) - FAA forecast(base year)) * share of growth
project size = sum over years 1..N of extra(year) * fee / (1 + interest rate)^year
```

| Assumption | Default | Allowed | Why |
|---|---:|---|---|
| Fee per boarding passenger | $4.50 | up to $4.50 | Legal maximum, [49 USC 40117](https://www.law.cornell.edu/uscode/text/49/40117) |
| Years | 20 | 5 to 30 | Engineering assumption |
| Interest rate | 5% | 0% to 15% | Engineering assumption |
| Share of FAA growth that happens | 100% | 10% to 150% | Low and high cases use half and one and a half times this |

All four can be changed in the form below a ranking, or in chat: "use a $3 fee and 15 years".

Results for 2025 with the defaults, middle case:

| Airport | Score | Project size | Per current passenger |
|---|---:|---:|---:|
| Bangor (BGR) | 61.5 | $5.4 million | $12.58 |
| Burlington (BTV) | 43.6 | $8.3 million | $11.67 |
| Portsmouth (PSM) | 41.7 | $0 | $0.00 |
| Boston (BOS) | 34.4 | $285.4 million | $13.46 |
| San Francisco (SFO) | 42.3 | $432.1 million | $16.55 |
| Los Angeles (LAX) | 30.9 | $526.2 million | $14.28 |

How to read it:

- **Pressure and project size answer different questions.** Bangor has the strongest pressure in New England, but
  the fees of its extra passengers repay only a small project.
- **Large airports lead because they are large.** The amount per current passenger removes that effect.
- **Portsmouth gets $0** because the FAA expects no growth there, although it grew 47% in 2025.
- **Santa Ana (SNA) is marked**: a legal passenger cap may not allow the forecast growth.

Why this is an upper estimate:

- The fee belongs to the airport, needs federal approval and may only pay for approved projects. It is not investor
  profit, and it may already be committed to older projects.
- Free award tickets, more than two boardings on a one-way trip and small aircraft in Alaska are exempt.
- All extra passengers are taken to depend on the project. Some would come without it.

Rent, parking, shops and other income are left out, which works in the other direction.

A missing forecast year gives "Not available", never zero.

## What would turn this into an investment case

Peak-hour terminal and security capacity, gate use, runway limits, approved projects, costs and expected revenue.
The airport master plan and a terminal capacity study are the natural next sources.
