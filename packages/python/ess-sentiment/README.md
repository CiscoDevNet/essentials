# ess-sentiment

Deterministic, offline sentiment scoring for short messages such as chat and email
subjects. The same text always gets the same score.

```bash
ess-sentiment "Thanks, this is great!" "The build is broken again"
```

```
positive  +0.807  Thanks, this is great!
negative  -0.477  The build is broken again
```

```python
from ess_sentiment import analyze

result = analyze("Thanks, this is great!")
result.label      # SentimentLabel.POSITIVE
result.compound   # 0.807
```

The default engine is [VADER](https://github.com/cjhutto/vaderSentiment): a bundled
lexicon tuned for short informal text (emoji, capitalization for emphasis, negation). It
needs no network and no model download. It is weak on sarcasm and long-form prose; the
optional transformer engine handles nuance better at the cost of PyTorch and a model
download of roughly 500 MB on first use.

## Installation

In a `uv` workspace:

```toml
[project]
dependencies = ["ess-sentiment"]

[tool.uv.sources]
ess-sentiment = { workspace = true }
```

For the transformer engine, depend on `ess-sentiment[transformer]` instead.

## Usage

### CLI

```text
ess-sentiment [--json | --plain] [--engine vader|transformer] [--field KEY] TEXT...
ess-sentiment [options] -
```

| Option | Description | Default |
| ------ | ----------- | ------- |
| `TEXT...` | Texts to score, or `-` to read one per stdin line. A stdin line starting with `{` is a JSON record; its `--field` key is scored and its `id` is carried through. | Required |
| `--engine` | `vader` or `transformer`. | `vader` |
| `--field` | Key holding the text in JSON input records. | `text` |
| `--json` / `--plain` | Force JSON Lines or tab-separated output. JSON Lines is automatic when stdout is not a terminal. | Automatic |

Each JSON record has `id`, `text`, `label`, `compound`, `positive`, `neutral`, `negative`,
and `engine`.

```bash
printf '%s\n' "ship it" "blocked again" | ess-sentiment -
some-tool list | ess-sentiment - --field body | jq -c 'select(.label == "negative")'
```

Exit codes: `0` success, `1` failure (for example, the transformer extra is missing),
`2` usage error.

### Python

| Name | Description |
| ---- | ----------- |
| `analyze(text, engine=None) -> SentimentResult` | Score one text. Uses a shared VADER engine unless `engine` is given. |
| `analyze_batch(texts, engine=None) -> list[SentimentResult]` | Score several texts in order. |
| `get_engine(name="vader") -> SentimentEngine` | Build an engine by name. Raises `EngineUnavailableError` when the transformer extra is missing. |
| `SentimentResult` | Frozen dataclass: `label`, `compound` (-1 to 1), `positive`, `neutral`, `negative`, `engine`. `to_dict()` for JSON. |
| `SentimentEngine` | Protocol with `name` and `analyze(text)`; implement it to add a backend. |
| `label_for(compound)` | `positive` at 0.05 and above, `negative` at -0.05 and below, `neutral` between. |

## Running Tests

```bash
uv run pytest packages/python/ess-sentiment/
```

## License

Apache-2.0. VADER is MIT-licensed.
