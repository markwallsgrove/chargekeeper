# Glossary

**Owner**: the person whose car Chargekeeper looks after.

**Car**: one EV, set up as its own config entry with its own settings, history and car tag.

**Passive mode**: Chargekeeper advises and records shadow plans but never controls charging. The default.

**Active mode**: Chargekeeper controls charging to follow the plan: it sets the charge limit and starts and stops charging, at the charger switch when there is one, else at the car. It never wakes the car.

**Shadow plan**: the plan Chargekeeper would have followed in Passive mode, kept to compare with what happened.

**Charge session**: one continuous period of charging, at home or away.

**Health band**: the range of charge level the car rests in when nothing is due.

**Reserve floor**: the charge level the car must never be planned to fall below.

**Readiness margin**: the extra charge kept for an ordinary day's driving, taken from past use (p90 day by default).

**Calibration charge**: a regular charge to 100% so the car can measure its charge level accurately. Used for LFP.

**Need**: a charge level the car must reach by a time, from a calendar event, the Owner or a learned departure.

**Car tag**: the text in a calendar event's title or description that marks it as a need for one car, such as `#tessi 80%`. A tag in the title wins.

**State of health**: usable capacity now as a share of usable capacity when new.

**Command budget**: the most commands Chargekeeper may send to the car in a local day: 30. Commands to the charger do not count.

**Current control**: the entity Chargekeeper changes to set the charging current, on the car or the charger.

**Trip**: one usage period: the car away from home, from departure to return.

**Departure**: the car leaving home.

**Daily use**: how much charge level the car loses in one local day, driving and standby together. The p90 day is the day that nine days in ten use less than.

**Assumed level**: the last charge level seen, used for the plan while the car's level is unknown, as when it sleeps after a restart. Active mode and notifications wait for the car to report.

**Days learned**: how many complete days of the last four weeks Chargekeeper has seen.

**Commuter**: a usage pattern where the car leaves at a regular time on at least three weekdays.

**Irregular use**: a usage pattern with fewer than three regular weekdays.

**Tariff**: what the Owner pays for electricity and when: a daily schedule of prices, or the price entities Home Assistant already has.

**Off-peak window**: a daily period when electricity costs less, in local time. It may run past midnight.

**Export price**: what a kWh of solar earns when exported. Charging from solar costs this much.

**Charge block**: one contiguous period of charging at a steady power.

**Ready floor**: the level the car must have at each need: the reserve floor plus the readiness margin, and never below the health band.

**Plan explanation**: why the plan is what it is, in four steps: hard limits, need, rest from grid, charges.

**Watched calendar**: every Home Assistant calendar. Its events with a car tag become needs.

**Event need**: a need from a watched calendar or one the Owner adds. Its level comes from the car tag (`#tessi 80%` or `#tessi 250km`), else from the trip to the event's location and back, else a full battery.

**Plain car tag**: `#car` in a calendar event. It counts only while there is one car.

**Winter factor**: how much more energy a km takes from November to March: 1.1 until trips in both seasons show the real ratio.

**Charger switch**: the charger's own switch that pauses and resumes charging, such as the Zaptec charging switch. A plug charger has none.

**Charge now**: the Owner's override in Active mode: charge now to a level, the top of the health band unless the Owner says otherwise, until the car reaches it or is unplugged. Then the plan takes over. A charge limit the Owner sets on the car starts one to that limit.

**Readiness report**: how the car would have done on its shadow plans over the logged days: the days it would have been ready for each departure, and how much less time it would have spent above the health band. It says the car is ready for Active mode once four weeks are learned.

**Notification**: a message to the Owner through a Home Assistant notify service: plug in before a charge, an ambiguous car tag, two cars needing one charger at once, the sun falling short of a sunlit charge, or the car ready for Active mode. Each goes once.

**Plug-in reminder**: the notification sent when the car is home and unplugged and its next charge starts within 3 hours.

**Not driving**: the Owner says the car will not drive for one need, so the plan leaves out that need and its charge.

**Snooze**: send a notification again an hour later, if it still holds then.

**Grid export**: the power the home sends to the grid, in W: positive while exporting, negative while importing.

**Spare solar**: the power the home would export if the car were not charging: grid export plus the car's draw.

**Following export**: in Active mode, charging from spare solar: start once it stays high enough, move the current with it, and pause once it stays too low.

**Solar forecast**: the spare solar expected each hour, from production forecasts such as one Forecast.Solar entry per roof face, or else from the weather's cloud cover and the spare solar seen on clear days.

**Sun first**: booking a need's charge in sun hours when the solar forecast beats the energy it needs by the solar margin.

**Solar margin**: how much more spare solar than a need's energy the forecast must give before the plan waits for the sun.

**Grid fallback**: the grid charge kept booked after a sunlit charge, which tops up whatever the sun did not give.

**Decision log**: every plan, action and held back command for one car, numbered in order and kept for a year, with the outcome of each need and day. The same decision made again folds into one entry with a count.

**Decision**: one entry in the decision log: a plan, a command sent, or a command held back and why.

**Outcome**: how a decision turned out: a need met or missed at its time, or a day's home charging cost, hours outside the health band and commands sent.
