# Internal interfaces (stable contract for tests)

These signatures are fixed so that tests can be written from the specification
without reading the implementation.

## Values

* An event is the parsed JSON object of one delivery (a `dict`).
* `MISSING` (from `app.engine`) is the sentinel for a missing fact.
  Fact resolvers return `MISSING` for absent values **and** for JSON `null`.

## `app.features`

```python
compute_feature(name: str, history: list[dict], event: dict) -> object | None
```

* `history`: every valid, non-duplicate event already processed in the night, in
  `seq` order (all event types, whatever decision they got). It never contains
  `event` itself.
* `event`: the current event.
* Returns the feature value, or `None` when the feature is missing (including
  names that are not in the keyword table).

## `app.engine`

```python
MISSING  # sentinel
eval_cond(cond: dict, get: Callable[[str], object]) -> bool
```

* `cond` uses the compiled-rule condition language of Rule Language §1.1
  (`{"fact","op","value"}`, `{"all": [...]}`, `{"any": [...]}`, `{"not": c}`).
* `get(name)` returns the fact value or `MISSING`.

```python
select_rules(compiled_rules: list[dict], get) -> list[dict]
```

* `compiled_rules`: items `{"id","priority","enabled","when","then","stop"}`.
* Returns matched rules in evaluation order (enabled only, ascending priority
  then id by codepoint, honouring `stop`).

## End-to-end helper: `tests.helpers`

```python
run_night(deliveries: list[dict], compiled: dict[str, dict]) -> list[tuple[int, dict]]
```

* `deliveries`: raw event dicts, sent one at a time in list order to
  `POST /decide` of a fresh app instance (each awaited before the next).
* `compiled`: maps a rule's exact `text` to its compiled form
  `{"when": cond, "then": {"decision","reason","freeze"}, "stop": bool}`; no
  model is called.
* Returns `(http_status, json_body)` per delivery.

```python
run_waves(waves: list[list[dict]], compiled) -> dict[tuple[str,int], list[tuple[int, dict]]]
```

* Each wave's deliveries are sent concurrently; waves run one after another.
* Result keyed by `(session_id, seq)`, one entry per delivery of that seq.
