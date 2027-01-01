# Contributing

## Development environment

Use Windows 10/11 x64 and Python 3.8 x64. The release tests are run with:

```powershell
python -B -m unittest discover -s tests -p "test_*.py"
```

No dependency installation is required for the validated Python 3.8 runtime;
`desktop_agent/libs` contains the Windows wheels used by the release.

## Change rules

- Keep one-way dependency direction: Codex Prism may start and configure this
  service, but Desktop Agent code must not import Prism modules.
- Keep RPC and MCP contracts backward compatible unless the integration schema
  version and tests are updated together.
- Put normative rules for executing agents in `AI_USAGE.md` and the compact
  Prism-managed block. Keep installation and architecture prose in `README.md`.
- Add focused tests for behavior changes in RPC routing, window/input safety,
  draft intervention, MCP access state, or verification semantics.
- Do not commit `runtime/` state, tokens, screenshots, logs, or machine-specific
  interpreter paths.

Before submitting a change, run the full unit suite and confirm the working tree
contains no generated runtime files.

## License

AI Desktop Agent is licensed under GPL-3.0-only. By contributing, you agree
that your contribution is provided under the same license.
