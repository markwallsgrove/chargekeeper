# Chargekeeper

A Home Assistant integration that learns how your EV is used and charged, then plans charging to protect the battery, instead of topping up to 80% every night.

> [!IMPORTANT]
> Chargekeeper is in its spec phase. There is no code yet. See the [map](https://github.com/markwallsgrove/chargekeeper/issues/1) for the plan.

## What it will do

- Learn when you drive and how far, from data your car integration already polls. It never wakes the car.
- Keep the battery in a healthy band, with enough for an ordinary day and a reserve.
- Charge for trips in your calendar: tag an event `#tessi`, `#tessi 80%` or `#tessi 250km`.
- Charge from spare solar when the forecast is good, and from the cheapest grid time when not.
- Track charge sessions and battery health, with CSV export.
- Start in Passive mode, which only advises. Switch to Active mode once you trust it.
- Do everything through Claude too: every view and setting is an MCP tool.

Tesla first (Tesla Fleet integration), with manual entity mapping for other EVs. Works with a Zaptec charger for solar following.

## Licence

[MIT](LICENSE)
