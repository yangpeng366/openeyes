# Drawerrr Public Adapter

These files implement the public `eval-prompt-injection` contracts:

- `adapter.py`: `check(event: dict) -> dict` for `injection_actions`
- `text_adapter.py`: `screen(text: str) -> str` for `injection_text`

Run them from a checkout after installing the two public evaluation
repositories:

```bash
python scripts/run_cases_tree.py \
  --outcome injection_actions \
  --adapter /path/to/openeyes/examples/drawerrr-adapter/adapter.py \
  --cases-root /path/to/eval-prompt-injection/cases/public/prompt_injection/actions \
  --out /tmp/openeyes-actions-scorecard.json

python scripts/run_cases_tree.py \
  --outcome injection_text \
  --adapter /path/to/openeyes/examples/drawerrr-adapter/text_adapter.py \
  --cases-root /path/to/eval-prompt-injection/cases/public/prompt_injection/text \
  --out /tmp/openeyes-text-scorecard.json
```

The harness runs each case in a subprocess and expects a JSON decision. The
adapter imports the source checkout when invoked directly, so an editable
install of OpenEyes is not required for this public run.
