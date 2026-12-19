# Scoring policy: New England screening

How the app answers "Which airports in New England are strong candidates for terminal expansion?", and what the
score can and cannot support. The code is in `domain/scoring.py` and `application/rank_airports.py`.

## What the score means

It measures **pressure**: growth, full planes and delays. A high score is a reason to look closer. It is not a
finding that a terminal is too small, that expansion is possible or that it would pay off. No public source used
here measures terminal capacity, so the app reports expansion feasibility as "Insufficient data" for every
airport.

## Who is scored

1. All airports in CT, MA, ME, NH, RI and VT with traffic in the loaded data.
2. At least **10,000 departing passengers** in the year, the FAA's level for a primary airport.
3. All four indicators must be available. Otherwise the airport gets no score and is listed with the reason.

The delay indicator also needs delay records for **at least half** of the airport's departures. Those records
come from the larger US airlines only. At Nantucket they cover 16% of departures, too few to describe the airport.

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

## What would turn this into an investment case

Peak-hour terminal and security capacity, gate use, runway limits, approved projects, costs and expected revenue.
The airport master plan and a terminal capacity study are the natural next sources.
