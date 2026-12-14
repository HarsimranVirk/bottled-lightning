"""Live Salesforce specs (read-only, against the real org).

These are plain ``unittest`` cases. **Live modules must be named ``live_*.py``** so the
normal suite (``python -m unittest discover -s tests``, pattern ``test*.py``) and the VS
Code Testing sidebar never discover or run them. Run them explicitly:

    python -m unittest discover -s tests/live -p "live_*.py" -v

Every live module must also end with ``if __name__ == "__main__": unittest.main()``:
that is what lets the VS Code launch configs (``program: ${file}``) run whichever live
file is open, with the Playwright Inspector and element highlighting.
"""
