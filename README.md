# Chargekeeper

A Home Assistant integration that learns how your EV is used and charged, then plans charging to protect the battery, instead of topping up to 80% every night.

> [!IMPORTANT]
> Chargekeeper is early. It plans charging and, in Active mode, charges to the plan. In Active mode it also charges from spare solar. See the [map](https://github.com/markwallsgrove/chargekeeper/issues/1).

## Install

1. In HACS, add `https://github.com/markwallsgrove/chargekeeper` as a custom repository of type Integration, then download Chargekeeper. Or copy `custom_components/chargekeeper` into your config folder.
2. Restart Home Assistant.
3. Go to Settings → Devices & services → Add integration → Chargekeeper. Add one entry per car.

Pick a Tesla Fleet car and Chargekeeper finds its entities, or map them by hand. Then pick the charger's entities and the grid export, if you have them. To change them later, such as a charger set up after the car, pick Reconfigure on the car or ask your assistant (`set_charger`). It reads the battery chemistry from a Tesla VIN and asks when it cannot tell. It offers to enable entities Home Assistant ships disabled, such as the odometer.

The Chargekeeper panel in the sidebar (admins only) shows the plan, the forecast, needs, usage, battery health and charge sessions, explains the plan and holds the settings.

To use the tools from Claude or another assistant, pick the Chargekeeper API in the MCP server or a conversation agent.

## What it will do

- Learn when you drive and how far, from data your car integration already polls. It never wakes the car.
- Keep the battery in a healthy band, with enough for an ordinary day and a reserve.
- Charge for trips in your calendar: tag an event `#tessi`, `#tessi 80%` or `#tessi 250km`.
- Charge from spare solar when the forecast is good, and from the cheapest grid time when not. Point `set_solar` at a grid export sensor and a forecast: Forecast.Solar entries (one per roof face) or a weather entity. In Active mode the charging current follows export, changing at most every 15 minutes. A grid fallback stays booked behind each sunlit charge.
- Track charge sessions and battery health, with CSV export.
- Log every decision and score it against what happened: needs met or missed, cost against plan and hours outside the health band.
- Start in Passive mode, which only advises. The readiness report shows how its plans would have done. Switch to Active mode once you trust it: the Mode select, or `set_mode`.
- In Active mode, start and stop charging at the Zaptec charger, or with the car's own switch on a plug charger. The car only gets a command while it is online, at most 30 a day.
- Tell you through your phone (`set_notify`, such as `notify.mobile_app_pixel`): plug in 3 hours before a charge, with Snooze 1 h and Not driving buttons; an ambiguous `#car` tag; two cars needing one charger at once; when the sun fell short and the grid charge takes over; and when the car is ready for Active mode.
- Do everything through Claude too: the panel calls the same tools as the MCP server, so every view and setting is an MCP tool.

Tesla first (Tesla Fleet integration), with manual entity mapping for other EVs. Works with a Zaptec charger for solar following.

## Licence

[MIT](LICENSE)
