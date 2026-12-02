# Battery research (ticket #2)

Research for [#2](https://github.com/markwallsgrove/chargekeeper/issues/2), against map [#1](https://github.com/markwallsgrove/chargekeeper/issues/1). Target car: 2021 Shanghai Model 3 SR+, CATL LFP, 52.5 kWh usable, single-phase Zaptec Go at about 238 V.

Primary sources only. A claim marked **unverified** comes only from a secondary source, a search snippet or a preprint. "Unknown" means no primary number was found.

## Summary

- Calendar ageing does not rise smoothly with SoC. It steps up where the graphite anode gets nearly full: about 60% SoC for NCA/NMC, above about 70% for LFP ([Keil 2016](https://iopscience.iop.org/article/10.1149/2.0411609jes)). Heat makes every plateau worse.
- For LFP, Keil found no extra fade from 70% up to 100%. For NMC there is a steep extra rise at 100%.
- Cycle fade grows with depth of discharge for all chemistries. LFP is the least sensitive ([Preger 2020](https://doi.org/10.1149/1945-7111/abae37)).
- Charge only what is needed, just before departure: this cuts calendar ageing ([Wikner 2018](https://doi.org/10.3390/app8101825), NMC/LMO).
- No open primary source quantifies AC 7 kW vs DC fast charging for a car. Unknown.
- Tesla's LFP advice to charge to 100% once a week is confirmed: the Tesla app shows it for the owner's 2021 Model 3 SR+ LFP (owner observation, 2 Dec 2026). The reason could not be read from tesla.com (HTTP 403 and bot challenge).
- Zaptec: change installation `AvailableCurrent`, not charger `maxChargeCurrent`; at most once every 15 minutes; below about 6 A the car gets no current.
- AC charging at low current wastes a larger share of energy. Single-phase 8 A loses several points more than 16 A or 32 A ([Brincourt, EVS38](https://evs38.org); [Reick 2021](https://doi.org/10.3390/vehicles3040043)).

## 1. Calendar ageing vs SoC and temperature

**Keil et al. 2016**, "Calendar Aging of Lithium-Ion Batteries: I. Impact of the Graphite Anode on Capacity Fade", J. Electrochem. Soc. 163 A1872, [doi 10.1149/2.0411609jes](https://iopscience.iop.org/article/10.1149/2.0411609jes) (open access).

- Cells: NCA (Panasonic NCR18650PD), NMC (Sanyo UR18650E), LFP (A123 APR18650M1A). Stored 9 to 10 months at 16 SoC levels from 0 to 100%, at 25, 40 and 50 °C.
- Fade forms plateaus 20 to 30% SoC wide, set by the graphite anode potential.
  - NCA/NMC: medium plateau about 30 to 60%, then a marked step at about 60%.
  - LFP: medium plateau about 40 to 70%, then a step above about 70%.
- High SoC:
  - LFP: no additional fade toward 100% (lower max voltage, stable cathode lattice).
  - NCA: a somewhat higher fade from 80% to 100%.
  - NMC: a steep increase at 100%.
- Temperature: more fade at 40 and 50 °C than at 25 °C for every chemistry. At 50 °C the transition zone widens.
- LFP rate at 9 months: about 0.2 percentage points per month at 25 °C, about 0.5 at 50 °C.
- Authors' advice: avoid storage SoCs that put the anode at low potential, that is, above the step.

**Wikner and Thiringer 2018**, "Extending Battery Lifetime by Avoiding High SOC", Appl. Sci. 8(10) 1825, [doi 10.3390/app8101825](https://doi.org/10.3390/app8101825) (open access). NMC/LMO cells, 3 years of tests.

- Calendar-only model at 25 °C: 80% capacity after 32 years at 15% SoC vs 10 years at 90% SoC (their equations 5, 6), so storing low triples calendar life.
- With realistic driving, calendar ageing was a large part of total ageing.
- Conclusion: charge only the energy needed, with a small DoD, just before driving.

**Naumann et al. 2018**, LFP/graphite (Sony/Murata), J. Energy Storage 17:153, [doi 10.1016/j.est.2018.01.019](https://doi.org/10.1016/j.est.2018.01.019). 29 months, 17 storage points. The abstract confirms a 5-parameter model of SoC and temperature. The full text is paywalled, so its numbers are unknown here.

LFP at 100% vs 50% SoC over one year: one review quotes about 5% vs 3% loss at 25 °C for a 2.3 Ah cell. Unverified (secondary, single cell).

## 2. Cycle ageing vs depth of discharge and charge rate

**Preger et al. 2020**, "Degradation of Commercial Lithium-Ion Cells as a Function of Chemistry and Cycling Conditions", J. Electrochem. Soc. 167 120532, [doi 10.1149/1945-7111/abae37](https://doi.org/10.1149/1945-7111/abae37) (open access).

- LFP, NCA and NMC 18650 cells. SoC windows 40 to 60%, 20 to 80% and 0 to 100%. 15, 25 and 35 °C. Discharge 0.5C to 3C. Charge always 0.5C.
- Fade rose with DoD for every chemistry. NCA and NMC degraded much faster at full DoD than at partial DoD. LFP was less sensitive.
- LFP had the longest cycle life of the three.
- Discharge rate mattered little for LFP and NMC.
- Charge rate was not varied, so this paper says nothing about AC vs DC.

**AC (about 7 kW) vs DC fast charging**

- 7 kW on a 52.5 kWh pack is about 0.13C. DC fast charging is often 1C or more.
- Shirk and Wishart, "Effects of Electric Vehicle Fast Charging on Battery Life and Vehicle Performance", SAE 2015-01-1190, INL ([OSTI 1236824](https://www.osti.gov/biblio/1236824)): four Nissan Leafs, two on L2 AC and two on 50 kW DC. The results could not be read (the preprint PDF has no text layer; the SAE paper is paywalled). Numbers unknown.
- No open primary source found that gives a fade number for 7 kW AC vs DC on an LFP car. Unknown.
- For chargekeeper this matters little: the Zaptec Go is AC only, and 7 kW and below is far under the rates studied in DC fast charging work.

## 3. Tesla guidance

tesla.com returned HTTP 403 to automated fetches and a bot challenge in the browser. Everything here except the weekly 100% for the target car comes from search-engine snippets of Tesla pages, and is **unverified** until someone reads the pages by hand.

- Model 3 manual, High Voltage Battery Information: [GUID-7FE78D73](https://www.tesla.com/ownersmanual/model3/en_us/GUID-7FE78D73-0A17-47C4-B21B-54F641FFAEF4.html). The current snippet defers to the touchscreen for the recommended daily and trip limits. It says to keep the limit at about 80% where the touchscreen recommends 80%, and to avoid leaving the battery at or near 0% or 100% for long periods.
- Model Y manual snippet, [GUID-BEE08D47](https://www.tesla.com/ownersmanual/modely/is_is/GUID-BEE08D47-0CE0-4BDD-83F2-9854FB3D578F.html): for LFP, keep the limit at 100% even for daily use, and charge to 100% at least once a week.
- 2017 to 2023 Model 3 manual PDF: [Owners_Manual.pdf](https://www.tesla.com/ownersmanual/2017_2023_model3/en_us/Owners_Manual.pdf). Not read.
- Model S/X snippets: below 90% for daily use.
- Confirmed for the target car: the Tesla app tells the owner of the 2021 Model 3 SR+ LFP to charge to 100% weekly (owner observation, 2 Dec 2026).
- Why weekly 100% (BMS calibration): stated only in forums. No Tesla source found. Unknown.

Related primary evidence:

- [Rosenberger et al. 2024](https://doi.org/10.3390/wevj15060268), World Electr. Veh. J. 15, 268, tested a 2020 Model 3 SR+ LFP.
  - Near full, two cells rise in voltage faster than the rest. Charging drops to reduced constant power, then constant voltage at 3.8 V per cell.
  - The BMS balances passively. After an 88% target it restarted charging several times over 36 h.
  - This fits a need to reach the top of the curve now and then, but the paper does not say it is for calibration.
- LFP's open-circuit voltage is flat over most of the SoC range. A preprint ([arXiv 2410.23646](https://arxiv.org/pdf/2410.23646)) puts it at about 100 mV from about 34% to 90% SoC, so small voltage errors become large SoC errors. Unverified (not peer reviewed). This is the usual explanation for why an LFP BMS needs a full charge to re-anchor its SoC.

## 4. Zaptec guidance

All primary, from [docs.zaptec.com](https://docs.zaptec.com).

- **Which setting to change.** [Update charger](https://docs.zaptec.com/reference/api_chargers_id_update_post): `maxChargeCurrent` and `minChargeCurrent` "should generally not be used", as they override the load balancer. Use installation `AvailableCurrent` ([Update installation](https://docs.zaptec.com/reference/api_installation_id_update_post)).
- **Change interval.**
  - [Usage guidelines](https://docs.zaptec.com/docs/api-usage-guidelines): update installation current settings no more than once every 15 minutes.
  - [Dynamic load balancing](https://docs.zaptec.com/docs/dynamic-load-balancing-with-the-zaptec-api): same 15 minutes. Frequent current or phase changes may make the car interrupt the session.
  - Update installation: changes apply at once, and cars adjust within about 5 s.
- **Minimum current.** `maxChargeCurrent` range 0 to 32 A. Below the charger's minimum, "usually 6A", no current is allocated. `minChargeCurrent` defaults to 6 A.
- **Pause and resume** ([Start and stop](https://docs.zaptec.com/docs/approaches-to-start-and-stop-charging-during-a-session)):
  - Below 6 A pauses; 6 A or more resumes.
  - Prefer commands 506 (StopChargingFinal) and 507 (ResumeCharging). Use one method per session.
  - Update only when the change is at least 0.10 A. Avoid small corrections and frequent rapid updates.
- **API limits.**
  - [Rate limiting](https://docs.zaptec.com/docs/api-rate-limiting): 10 requests/s per user, burst 15. A 429 carries Retry-After (1 s). The token endpoint is limited per IP.
  - [Fair use](https://docs.zaptec.com/docs/api-fair-use-policy): no aggressive polling; use Service Bus for state; send a User-Agent.
- The Zaptec Go does not switch phases.

## 5. The 6 A minimum and losses at low current

**6 A**

- IEC 61851-1 (control pilot, [IEC webstore](https://webstore.iec.ch/en/publication/6029)) and SAE J1772 are paywalled.
- Secondary sources (a TI design guide, patents, [arXiv 2305.08037](https://arxiv.org/abs/2305.08037)) say a 10% PWM duty means 6 A, with current = duty × 0.6 A between 10% and 85%. Unverified against the standard text.
- Zaptec's own doc says the minimum is "usually 6A" (primary).
- At 238 V single-phase, 6 A is about 1.43 kW. That is the lowest steady power the car can take.

**Losses at low current**

- [Brincourt et al., EDF R&D, EVS38 2025](https://evs38.org) (conference paper): grid-to-battery efficiency, single-phase.

  | Car | 8 A | 10 A | 16 A | 32 A |
  |---|---|---|---|---|
  | e-Corsa | 80.8% | 83.8% | 88.0% | 88.2% |
  | Leaf e+ | 88.0% | 89.1% | 90.7% | 89.8% |
  | Zoé | 65.0% | 70.4% | 82.1% | 83.9% |

  At 8 A some cars draw up to about 30% more from the grid than at 32 A. Car systems that stay on while charging draw several hundred watts.
- [Reick et al. 2021](https://doi.org/10.3390/vehicles3040043), Vehicles 3(4) 43: losses of 12.8% to 20.4% across two cars. Best was 3-phase 16 A. Worst was single-phase 10 A.
- [Rosenberger 2024](https://doi.org/10.3390/wevj15060268): the Model 3 SR+'s lowest AC setting is 4 A, about 920 W at 230 V (car-side setting; a Zaptec will not allocate below about 6 A).
- No primary loss curve for the Model 3 SR+ at 6 A was found. Unknown.

## Recommended defaults

The map-#1 percent band applies to resting SoC. "Policy" means the choice has no battery evidence behind it.

### LFP (target car)

| Setting | Default | Reasoning | Source |
|---|---|---|---|
| Health band (resting SoC) | 30 to 60% when no trip is near; never sit above 70% longer than needed | Keil's LFP step is above about 70%. 40 to 70% is the medium plateau; below 40% is lower again. Heat makes it worse, so prefer the low end in summer | Keil 2016 |
| Reserve floor | 20% | Policy. Shallow DoD helps (Preger), and Tesla says avoid near 0% for long (unverified). No paper gives a floor number | Preger 2020; Tesla snippet (unverified) |
| Readiness margin | p90 of daily use | Policy. No battery evidence. Raise it if p90 misses too often | none |
| Calibration charge | 100% once a week, timed to finish just before departure | Tesla advice for LFP, shown in the Tesla app for the target car (owner observation). Flat LFP voltage curve makes a full charge the reliable SoC anchor (preprint). Keil shows little extra calendar harm from 70% to 100% for LFP, so short time at 100% costs little | Tesla app (owner observation); arXiv 2410.23646 (unverified); Rosenberger 2024; Keil 2016 |
| Ready-before-need | Finish 30 to 60 min before departure | Less time at high SoC lowers calendar ageing. The 30 to 60 min buffer is policy, to cover Rosenberger's top-up and balancing near full | Wikner 2018; Rosenberger 2024 |
| Min current-change interval | 15 min | Zaptec limit; more often may interrupt charging | Zaptec docs |
| Min current | 6 A (about 1.43 kW at 238 V); pause below | Zaptec allocates nothing below about 6 A. Prefer higher current where the plan allows, as 6 to 10 A wastes more | Zaptec docs; EVS38; Reick 2021 |

### NMC/NCA

| Setting | Default | Reasoning | Source |
|---|---|---|---|
| Health band (resting SoC) | 30 to 55% when no trip is near | Keil's step is at about 60% for NCA/NMC. Wikner: 15% vs 90% gives 3 times the calendar life | Keil 2016; Wikner 2018 |
| Reserve floor | 20% | Policy. Same reasons as LFP. NMC/NCA are more DoD-sensitive than LFP | Preger 2020 |
| Readiness margin | p90 of daily use | Policy | none |
| Calibration charge | None | No primary source asks for one. Tesla suggests about 80% max daily for NMC/NCA (unverified). Keil shows NMC fade jumps at 100% | Keil 2016; Tesla snippet (unverified) |
| Ready-before-need | Finish 30 to 60 min before departure | Same as LFP. Matters more here, as time above 60% costs more | Wikner 2018; Keil 2016 |
| Min current-change interval | 15 min | Zaptec | Zaptec docs |
| Min current | 6 A; pause below | Zaptec | Zaptec docs |

## Contradictions with map #1

Map #1 adopted the bands from 1 and 2 on 2 Dec 2026: 30 to 60% for LFP, 30 to 55% for NMC/NCA.

1. **Band 50 to 70% for LFP.** It sits on Keil's LFP medium-fade plateau (40 to 70%). Fade there at 40 to 50 °C is among the highest Keil saw for LFP. Below 40% is lower, though the gain depends on temperature. The upper edge, 70%, is right at the step. A lower band (30 to 60%) fits the evidence better.
2. **Same band for NMC/NCA.** 60 to 70% is above Keil's step at about 60%. An NMC/NCA band should top out at about 55 to 60%.
3. **300 W import below 6 A.** No contradiction. The map keeps charging at the 6 A minimum (about 1.43 kW at 238 V) and allows up to 300 W from the grid when solar surplus is just under that, pausing after 10 min of low surplus. Note this runs where single-phase losses are highest (EVS38, Reick), so the import allowance should stay small.
4. **1 A deadband.** Zaptec gives no 1 A figure; it says change only if the difference is at least 0.10 A, and rate-limit updates. Not a contradiction, but the 1 A is policy, not a Zaptec rule.
5. **15 min change interval.** Matches Zaptec. No contradiction.
6. **LFP 100% weekly.** No contradiction. The Tesla app tells the owner to charge the 2021 Model 3 SR+ LFP to 100% weekly, matching the map. Only the reason (BMS calibration) lacks a Tesla source.

## Open / unverified

- Tesla guidance other than the weekly 100% (section 3): tesla.com blocked automated fetches. Someone should read the Model 3 "High Voltage Battery Information" page and the 2017 to 2023 Model 3 PDF manual by hand.
- Reason for the weekly LFP 100%: forum only. Unknown from Tesla.
- AC 7 kW vs DC fast fade numbers: unknown (INL SAE 2015-01-1190 not readable).
- Naumann 2018 LFP calendar numbers: paywalled, unknown.
- LFP flat OCV figure: preprint only (arXiv 2410.23646).
- IEC 61851 6 A and the duty-cycle formula: secondary sources only; the standard is paywalled.
- Model 3 SR+ charging efficiency at 6 A single-phase: unknown.
- Cell chemistry and temperature: Keil's cells are A123 LFP, not CATL. Lab cells at fixed temperature are not a car pack with thermal management. Treat thresholds as about ±10% SoC.
- Policy choices with no battery evidence: reserve floor 20%, readiness margin p90, the 30 to 60 min ready-before-need buffer.
