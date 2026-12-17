# Contributing

## Dev environment

Requires [`mise`](https://mise.jdx.dev/) for managed toolchains.

```sh
mise install
npm ci
mise exec -- pip install -e '.[dev]'
mise exec -- pre-commit install
```

`mise install` resolves the pins in `mise.toml` (Python, ruff, shellcheck, shfmt, actionlint, gitleaks, yamllint, pre-commit). `pre-commit install` registers the git hook so checks run on every commit.

The optional React/Ink console uses the mise-pinned Node.js 22 toolchain. Run
`npm run check` for lint, formatting, strict TypeScript, state/lifecycle/architecture
tests, and a build. Run `mise exec -- pytest -q` for the Python/bash suite. Both run
in the existing required CI checks; pre-commit also checks UI lint and types.

## Conventions

- One slice per PR (vertical, not horizontal)
- Squash merges into `main`
- Conventional commit prefixes (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`, `test:`)
- ADRs in `docs/adr/` for hard-to-reverse decisions

## More

TBD as the project takes shape.
