# Contributing to saidao

Thank you for helping. The quickest ways:

- **A wrong verdict:** open an issue with the template "Wrong verdict" and attach the
  `report.md` (and, if you can, `events.jsonl`) of the run.
- **A scenario idea**, for this competition or another one: open an issue with the template
  "Scenario idea", or attach a scenario file of your own.
- **Anything that should not be public:** DomitorAI@outlook.com.

## Pull requests

You are welcome to send one. Please know how it is handled: this repository shows **one commit
per version** (the history is replaced at every release; each version keeps its tag,
so older versions stay reachable). A pull request therefore cannot be
merged here as it is. We take the change over by hand, mention you in the release, and it comes
back in the next version. Small, focused changes with a test are easiest to take over.

Every pull request runs the quick self-test (`python3 src/tools/selftest.py /tmp/out --quick`
in the Docker image). Please run it yourself first.

By contributing you agree that your contribution is licensed under GPL-3.0-or-later, like the
rest of saidao.
