# Tests

Nothing to install: Python's `unittest` and Node's own test runner (Node 22.18 or later). No test uses the network,
waits, or writes to `site/src/data`. Run both from the repository's top folder:

```
python -m unittest discover -s tests/python
node --import ./tests/js/setup.mjs --test "tests/js/*.test.mjs"
```

- `python/` covers `ingest/`: privacy rules, DC's data server going wrong, robots.txt, news, events, homes, streets.
  `test_commands.py` runs the commands themselves in a temporary folder. `test_map.py` uses shapely if it's installed.
- `js/` covers the Workers, `site/src/lib`, `crime/src/lib` and the traffic email. `setup.mjs` lets plain Node load
  that code; `hoods.mjs` holds the made-up neighborhoods.

GitHub runs them when code changes (`.github/workflows/tests.yml`). They don't check the built pages; `tools/verify.mjs`
does. When something breaks in production, add a test with the date and what happened.
