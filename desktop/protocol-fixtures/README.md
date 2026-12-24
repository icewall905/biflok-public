# Protocol fixtures

One valid JSON example per `/v1/desktop` message, six invalid ones, and the JSON schema of the
models, shared by both sides of the protocol (`desktop-bee-plan/02-protocol.md`).

| Directory | Contents |
| --- | --- |
| `valid/` | One example per message type, named after the message's `type` (`turn.start.json`, `observe.result.json`, …). Each one is also a real frame: the data URL is a genuine 16×16 JPEG, so the frame checks run on every parse. |
| `invalid/` | Six messages, each broken in a different way (see below). |
| `schema.json` | `{"protocol": 1, "client": …, "server": …}`, exactly what `protocol.message_json_schema()` returns. |

`server/tests/test_desktop_protocol.py` and `desktop/tests/test_protocol*.py` load every file
here, so a change to either protocol module that the fixture does not describe fails a test.

## The invalid fixtures

| File | Broken because |
| --- | --- |
| `unknown_field.json` | `hello` carries a field the protocol does not define (`extra="forbid"`). |
| `missing_required.json` | `hello` without `version`. |
| `bad_type.json` | A `type` value no message has (`turn.started`). |
| `wrong_literal.json` | `turn.status.state` is `"dancing"`, not one of the three states. |
| `out_of_range.json` | `observe.result.note.importance` is 9; the range is 1–3. |
| `bad_frame.json` | The frame data URL is not valid base64. |

## Regenerating `schema.json`

`schema.json` is the checked-in schema, not a generated artefact to keep in sync by hand: after
changing either protocol module, rewrite it from the module and copy that module over its twin.

```bash
cd desktop
env -u LD_LIBRARY_PATH .venv/bin/python - <<'PY'
import json, pathlib
from biflok_desktop_bee.protocol import message_json_schema
pathlib.Path("protocol-fixtures/schema.json").write_text(
    json.dumps(message_json_schema(), indent=2) + "\n", encoding="utf-8")
PY
cp biflok_desktop_bee/protocol.py ../server/biflok/desktop/protocol.py
```
