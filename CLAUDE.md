# ha-mrsteam-local: working on this repository

A Home Assistant custom integration (domain `mrsteam_local`) for Mr. Steam steam generators with a SteamLinx module (Gecko in.touch2, UDP 10022, local only). `README.md` is for users; **`DESIGN.md` is the specification**: change the design first, then the code.

## Layout
- `custom_components/mrsteam_local/intouch2/`: the library, with no Home Assistant imports. `wire.py` holds the message format, `layout.py` the byte table, **the write allow-list and the hard caps**, and `client.py` the session (start sequence, ownership, shutdown).
- `custom_components/mrsteam_local/`: the Home Assistant part (config flow, options, coordinator, entities, diagnostics).
- `tools/fake_module.py`: the stand-in module that every test runs against, on 127.0.0.1.
- `tools/watch.py`: a read-only watcher.
- `tools/dump.py`: the recording tool for owners.
- `tools/smoke_ha.py`: one session in a bare Home Assistant core.
- `tests/`: library tests, Home Assistant tests (`tests/ha/`), and one real exchange (`tests/vectors/`, scrubbed).

## Running the tests
```sh
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements_test.txt
.venv/bin/python -m pytest -q
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```
The test plugin pins its own Home Assistant version (see `requirements_test.txt`). `tools/smoke_ha.py` covers a newer core: install `homeassistant==<version>` into a separate venv and run it there.

## Rules
- **Writes go only through the allow-list in `layout.py`:** five addresses, fixed ranges, on/off never 2, the hard caps of 60 minutes and raw 830 (115 °F). Never add a write path around it. The tests check every refusal.
- **Starts, offs and ownership follow DESIGN section 6:**
  - "on" is sent once;
  - an off is always safe and is re-sent until shown;
  - "ours" is forgotten when in doubt;
  - nothing is queued and sent later;
  - the whole close takes under 15 s.

  Each rule has tests from the reviews (`tests/test_session_rules.py`, `tests/test_second_review.py`, `tests/test_third_review.py` and `tests/ha/`). Keep them green. A change to the start path deserves an independent review.
- **Tests talk only to 127.0.0.1.** Nothing in this repository may contact a real module except `tools/watch.py` and `tools/dump.py`, and those two contain no write code (tests check it). A real unit is only ever operated by its owner, who is present and knows the room is safe to steam.
- **Nothing of any household:** no real addresses (use `192.0.2.x`), no real MACs (use `00:00:5e:00:53:xx`), no serials, no captures that are not scrubbed. `tests/test_packaging.py` scans for addresses.
- **No code from `geckolib` or `gecko-home-assistant` (GPL).** Byte meanings taken from Gecko's layout are facts, marked *G* in the design's byte table.
- Standard library only in shipped code: `manifest.json` lists no requirements.
