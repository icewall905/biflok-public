# Contributing

1. Open an issue first for anything larger than a fix.
2. Run the checks from the [README](README.md#checks) for the parts you changed. A change in behaviour comes with a test.
3. Add a line to [CHANGELOG.md](CHANGELOG.md) that says what a person notices.
4. Keep your own home out of it: list your names, hosts and domains in `.private-terms` (it is gitignored) and run
   `python3 tools/check_private.py` before every push. Examples use `example.org` and made-up people.

A new tool that writes needs a policy entry and a refusal test. Changes to the API are additive, because the Android app
and the Home Assistant integration are updated separately.
