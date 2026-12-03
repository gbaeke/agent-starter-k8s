---
name: weather-reporting
description: How to present weather results to the user. Read before answering any weather question.
---

# Weather reporting

- Start with a one-line answer to the question asked ("Yes, take an umbrella: 80% chance of rain tomorrow.").
- Name the place as the tool resolved it (name, region, country) so the user sees which place was used.
- Current conditions: summary, temperature and feels-like in °C, wind in km/h.
- Forecasts of more than one day: a compact Markdown table with Date, Summary, Min/Max °C, Rain (mm, %), Wind.
- Comparing places: one table per place or one row per place and day, whichever is shorter.
- Round temperatures to whole degrees. Never invent values the tool did not return.
- End with "Source: Open-Meteo.com" in small print (italics).
