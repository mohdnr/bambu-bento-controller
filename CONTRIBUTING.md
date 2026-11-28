# Contributing

Bug reports, hardware reports and small focused pull requests are welcome.

- **Hardware reports:** printer model and firmware, plug model and firmware, what worked and what
  didn't. Remove serial numbers, access codes, passwords and IP addresses from logs before posting.
- **Before a pull request:** run `uv run pytest` in `backend/`, and `npm run build && npx playwright test`
  in `frontend/`. Keep changes small and explain why in the description.
- **Dependencies:** avoid new ones where the standard library or an existing dependency will do. Pin
  exact versions. Versions newer than 14 days are not resolved (uv `exclude-newer`, npm
  `min-release-age`, Renovate `minimumReleaseAge`).
- **Scope:** the controller only reads printer status. Changes that send print, motion or
  configuration commands to the printer won't be accepted.
